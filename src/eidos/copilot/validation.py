"""Deterministic engineering validation (package R). Separate from the LLM; driven by the
`copilot_validation_policy` ruleset (config/seed/copilot/results.yaml).

`validate(req, answer, plan)` runs these checks and writes them to `answer.validation`:

| check                 | True                                   | False (-> needs_review)                     | None (unknown)         |
|-----------------------|----------------------------------------|---------------------------------------------|------------------------|
| unit_valid            | answer unit = / same dimension as req  | different dimension (MT vs Nos)             | a unit is missing      |
| location_valid        | every located source matches the label | a source is located elsewhere               | no source has location |
|                       | (or one of its aliases)                |                                             | / not a location dim.  |
| revision_valid        | sources carry the revision of the cell | a source has another revision               | not a revision column  |
| quantity_valid        | >= 0, integer for count units, within  | negative, fractional count, out of bounds,  | no numeric value       |
|                       | the magnitude bound of the dimension   | calculation errors                          |                        |
| evidence_sufficient   | >= 1 usable source, every calc input   | a value without usable evidence or an       | no value               |
|                       | evidenced                              | unevidenced calc input                      |                        |
| attributes_consistent | inch and mm sizes agree (NPS -> DN)    | e.g. 20" next to 450 mm                     | no paired sizes        |
| arithmetic_check      | calc result recomputed from its inputs | recorded result != recomputed               | no calculation         |
|  (passed/failed/n.a.) | (calc.arithmetic_check)                |                                             |                        |

Status: no value -> `conflict` when the sources disagree, else `needs_review` on errors, else `not_found`;
a value -> `conflict` on disagreement, `needs_review` on any failed check, low confidence or an explicit review
reason (`review_required`: a unit the model itself doubts; a value computed although no document states it), else
the basis status (direct_extraction -> supported, aggregated / calculated -> calculated). A blank is never 0.

Confidence (documented, deliberately coarse - two decimals, no fake precision):
    strength(e)   = method_strength[retrieval method]  (blended 50/50 with the retrieval score when 0..1)
    source        = direct:     max strength of the usable sources + corroboration bonus per extra document
                    calc / agg: min strength over the inputs (weakest link) x factor_calculated
    confidence    = source x factor_unknown_check^(#applicable checks that are unknown)
                           x factor_failed_check^(#failed checks), capped per status, rounded to 0.01
    not_found     -> None

Confidence factors (spec 10.2, Phase 6): `confidence_factors()` stores each measurable factor separately in
`validation["confidence_factors"]` (formulas in its docstring); `validation["acceptance"]` records the threshold
used: per domain from ruleset copilot_status (acceptance.by_domain, min_factors), else
copilot_validation_policy.min_confidence - so nothing changes until a domain is calibrated.
`validation["spec_status"]` is the spec status (eidos.copilot.status) at validation time.
"""

from __future__ import annotations

import logging
import re
from fractions import Fraction
from typing import Any

from eidos.copilot.calc import arithmetic_check, load_policy, parse_number, unit_info
from eidos.copilot.contracts import (
    EngineeringAnswerModel,
    EngineeringRequirementModel,
    EvidenceItem,
    QueryPlan,
)

log = logging.getLogger("eidos.copilot.validation")

CHECKS = ("unit_valid", "location_valid", "revision_valid", "quantity_valid", "evidence_sufficient",
          "attributes_consistent")


def _norm_label(s: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def _tokens(s: Any) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", str(s or "").lower()) if t}


def _norm_rev(s: Any) -> str:
    x = str(s or "").strip().lower()
    x = re.sub(r"^(rev(ision)?|r)[\s.\-_]*", "", x)
    x = re.sub(r"[\s.\-_]+", "", x)
    return x.lstrip("0") or ("0" if x else "")


def _location_names(req: EngineeringRequirementModel, plan: QueryPlan | None) -> list[str]:
    label = (req.dimension or {}).get("label")
    names = [label] if label else []
    if plan is not None:
        names += [a for a in (plan.location_constraints or {}).get("aliases") or [] if a]
        if (plan.location_constraints or {}).get("label"):
            names.append(plan.location_constraints["label"])
    if label:
        try:
            from eidos.copilot.aliases import location_aliases  # W

            names += [a for a in location_aliases(label) or [] if a]
        except Exception as e:  # noqa: BLE001
            log.debug("alias registry unavailable: %s", e)
    out, seen = [], set()
    for n in names:
        k = _norm_label(n)
        if k and k not in seen:
            seen.add(k)
            out.append(str(n))
    return out


def _loc_of(e: EvidenceItem) -> str | None:
    loc = (e.extracted or {}).get("location")
    if isinstance(loc, dict):
        loc = loc.get("label") or loc.get("name")
    return str(loc) if loc not in (None, "") else None


def _location_match(loc: str, names: list[str]) -> bool:
    nl = _norm_label(loc)
    lt = _tokens(loc)
    for n in names:
        nn = _norm_label(n)
        if not nn:
            continue
        if nl == nn or (len(nn) >= 3 and nn in nl) or (len(nl) >= 3 and nl in nn):
            return True
        nt = _tokens(n)
        if nt and nt <= lt:
            return True
    return False


def _usable(e: EvidenceItem, policy: dict) -> bool:
    keys = policy.get("usable_evidence_requires") or ["page_id", "ref_id", "document_version_id"]
    return any(getattr(e, k, None) for k in keys)


# ---------------------------------------------------------------------------------------------- inch / mm
def parse_inch(v: Any) -> float | None:
    """'20"', '1 1/2"', '1-1/2', '3/4 inch', 2 -> inches as float; None when not a size."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).lower().replace("inch", "").replace("in.", "").replace("″", "").replace('"', "").replace("nps", "")
    s = s.strip()
    m = re.fullmatch(r"(\d+)(?:[\s-]+(\d+)/(\d+))?", s)
    if m:
        whole = int(m.group(1))
        frac = Fraction(int(m.group(2)), int(m.group(3))) if m.group(2) else 0
        return float(whole + frac)
    m = re.fullmatch(r"(\d+)/(\d+)", s)
    if m and int(m.group(2)):
        return float(Fraction(int(m.group(1)), int(m.group(2))))
    return parse_number(s)


def size_consistency(attributes: dict, policy: dict) -> dict | None:
    """Compare paired inch / mm size attributes (NPS -> DN table, else x25.4). None when there is no pair."""
    inch_keys = policy.get("inch_attributes") or []
    mm_keys = policy.get("mm_attributes") or []
    inch = next((attributes.get(k) for k in inch_keys if attributes.get(k) not in (None, "")), None)
    mm = next((attributes.get(k) for k in mm_keys if attributes.get(k) not in (None, "")), None)
    if inch is None or mm is None:
        return None
    i, m = parse_inch(inch), parse_number(str(mm).upper().replace("DN", ""))
    if i is None or m is None or i <= 0 or m <= 0:
        return None
    table = policy.get("nps_to_dn") or {}
    key = f"{i:g}"
    expected = float(table[key]) if key in table else i * 25.4
    tol = float(policy.get("size_rel_tol") or 0.06)
    ok = abs(m - expected) <= tol * expected
    return {"ok": ok, "inch": inch, "mm": mm, "expected_mm": expected,
            "message": None if ok else f'size {inch} (≈ DN {expected:g}) does not match {mm} mm'}


# ---------------------------------------------------------------------------------------------- computed inputs
_CITATION_KEYS = {"constant": "constant", "reference": "reference", "attribute": "attribute", "cell": "cell"}


def _input_citation(inp: dict) -> str | None:
    """None for an evidence input; else the citation of a constant / reference / attribute / cell input ("" when
    it is missing)."""
    src = inp.get("source") if isinstance(inp, dict) else None
    if src not in _CITATION_KEYS:
        return None
    v = inp.get(_CITATION_KEYS[src])
    return str(v) if v not in (None, "", {}) else ""


def _input_strength(inp: dict, policy: dict) -> float:
    """Strength of a non-evidence calculation input: input_source_strength of the compute policy (a validation
    policy may override it); a cell input is never stronger than the confidence of the answer it was read from."""
    table = policy.get("input_source_strength")
    if not isinstance(table, dict):  # owned by the compute policy (copilot_compute_policy)
        from eidos.copilot.compute import compute_policy

        table = compute_policy().get("input_source_strength") or {}
    base = float(table.get(inp.get("source"), policy.get("default_strength", 0.6)))
    conf = inp.get("confidence")
    if inp.get("source") == "cell" and isinstance(conf, (int, float)) and not isinstance(conf, bool):
        base = min(base, float(conf))
    return base


# ---------------------------------------------------------------------------------------------- validate
def _plan(plan: Any) -> QueryPlan | None:
    if plan is None or isinstance(plan, QueryPlan):
        return plan
    try:
        return QueryPlan(**plan)
    except Exception:  # noqa: BLE001
        return None


def _strength(e: EvidenceItem, policy: dict) -> float:
    table = policy.get("method_strength") or {}
    # Q joins the channels that found a source with "+" ("doc_number+lexical"): the strongest one counts
    parts = [p.strip() for p in (e.retrieval_method or "").lower().split("+") if p.strip()]
    found = [float(table[p]) for p in parts if p in table]
    if not found:
        found = [float(v) for k, v in table.items() for p in parts if k in p]
    base = max(found) if found else float(policy.get("default_strength", 0.6))
    if e.score is not None and 0.0 <= float(e.score) <= 1.0:
        return 0.5 * base + 0.5 * float(e.score)
    return base


def validate(req: Any, answer: EngineeringAnswerModel, plan: Any = None, *,
             policy: dict | None = None) -> EngineeringAnswerModel:
    """Deterministic checks + status + confidence. Returns a new EngineeringAnswerModel."""
    req = req if isinstance(req, EngineeringRequirementModel) else EngineeringRequirementModel(**req)
    plan = _plan(plan)
    policy = policy if policy is not None else load_policy("copilot_validation_policy")
    calc_policy = load_policy("copilot_calc_policy")
    prev = dict(answer.validation or {})
    calc_info = prev.get("calc") or {}
    issues: list[dict] = []
    checks: dict[str, bool | None] = {c: None for c in CHECKS}
    applicable: set[str] = set()
    value = (answer.value or {}).get("value") if answer.value else None
    has_value = answer.value is not None and value is not None and str(value).strip() != ""
    num = parse_number(value) if has_value else None

    def issue(check: str, msg: str, severity: str = "error") -> None:
        issues.append({"check": check, "message": msg, "severity": severity})

    # ---- per-evidence facts
    dim = req.dimension or {}
    kind = dim.get("kind")
    loc_kinds = set(policy.get("location_dimension_kinds") or [])
    rev_kinds = set(policy.get("revision_dimension_kinds") or [])
    names = _location_names(req, plan) if kind in loc_kinds and dim.get("label") else []
    ev_checks = []
    for i, e in enumerate(answer.evidence):
        loc = _loc_of(e)
        rev = e.revision or (e.extracted or {}).get("revision")
        ev_checks.append({
            "index": i, "role": e.role, "usable": _usable(e, policy),
            "location": loc, "location_match": (_location_match(loc, names) if (loc and names) else None),
            "revision": rev,
            "revision_match": (_norm_rev(rev) == _norm_rev(dim.get("label"))
                               if (rev and kind in rev_kinds and dim.get("label")) else None),
            "ref": e.ref_id, "extracted": e.extracted or {}, "strength": round(_strength(e, policy), 2)})
    support = [c for c in ev_checks if c["role"] in ("support", "calc_input")]

    # ---- unit
    tunit = req.unit_normalized or req.unit_raw
    if tunit:
        applicable.add("unit_valid")
    aunit = (answer.value or {}).get("unit") if answer.value else None
    if has_value and tunit and aunit:
        tn, td = unit_info(tunit, calc_policy)
        an, ad = unit_info(aunit, calc_policy)
        if (tn or "").lower() == (an or "").lower() or (td and ad and td == ad):
            checks["unit_valid"] = True
        elif td and ad:
            checks["unit_valid"] = False
            issue("unit_valid", f"answer unit {aunit} ({ad}) is not compatible with {tunit} ({td})")
        else:
            checks["unit_valid"] = None
    for err in calc_info.get("errors") or []:
        if err.get("kind") == "unit":
            checks["unit_valid"] = False
            issue("unit_valid", err.get("message") or "unit conversion failed")

    # ---- location
    if kind in loc_kinds and dim.get("label"):
        applicable.add("location_valid")
        located = [c for c in support if c["location_match"] is not None]
        if any(c["location_match"] is False for c in located):
            checks["location_valid"] = False
            bad = sorted({c["location"] for c in located if c["location_match"] is False})
            issue("location_valid", f"source located at {', '.join(bad)}, not {dim.get('label')}")
        elif located:
            checks["location_valid"] = True

    # ---- revision
    if kind in rev_kinds and dim.get("label"):
        applicable.add("revision_valid")
        revs = [c for c in support if c["revision_match"] is not None]
        if any(c["revision_match"] is False for c in revs):
            checks["revision_valid"] = False
            issue("revision_valid", f"source revision differs from {dim.get('label')}")
        elif revs:
            checks["revision_valid"] = True

    # ---- quantity
    hard_calc_errors = [e for e in calc_info.get("errors") or []
                        if e.get("kind") != "unit" and e.get("severity") != "warning"]
    for e in calc_info.get("errors") or []:
        if e.get("severity") == "warning":
            issue("quantity_valid", e.get("message") or "warning", "warning")
    if has_value and num is not None:
        applicable.add("quantity_valid")
        ok = True
        if num < 0:
            ok = False
            issue("quantity_valid", f"negative quantity {value}")
        _, qdim = unit_info(aunit or tunit, calc_policy)
        if qdim in set(policy.get("integer_dimensions") or []) and abs(num - round(num)) > 1e-9:
            ok = False
            issue("quantity_valid", f"{value} is not a whole number of {aunit or tunit}")
        bound = (policy.get("magnitude_bounds") or {}).get(qdim) if qdim else None
        if bound is not None and abs(num) > float(bound):
            ok = False
            issue("quantity_valid", f"{value} exceeds the plausible bound {bound} for {qdim}")
        if hard_calc_errors:
            ok = False
        checks["quantity_valid"] = ok
    for e in hard_calc_errors:
        issue("quantity_valid", e.get("message") or "calculation error")
    if hard_calc_errors and checks["quantity_valid"] is None:
        checks["quantity_valid"] = False

    # ---- evidence sufficiency
    if has_value:
        applicable.add("evidence_sufficient")
        usable = [c for c in support if c["usable"]]
        calc = answer.calculation or {}
        # a computation whose inputs all come from config / the workbook (cells, attributes, constants) is
        # supported by those citations, checked per input below
        cited_only = bool(calc.get("inputs")) and all(_input_citation(i) for i in calc.get("inputs") or [])
        ok = bool(usable) or cited_only
        if not ok:
            issue("evidence_sufficient", "no usable source supports this value")
        for k, inp in enumerate(calc.get("inputs") or []):
            cite = _input_citation(inp)
            if cite is not None:  # a computed input from config / the workbook: cited by its key, not by evidence
                if not cite:
                    ok = False
                    issue("evidence_sufficient", f"calculation input {inp.get('name') or k + 1} "
                                                 f"({inp.get('source')}) has no citation")
                continue
            idx = inp.get("evidence_index")
            if idx is None or not (0 <= int(idx) < len(ev_checks)) or not ev_checks[int(idx)]["usable"]:
                ok = False
                issue("evidence_sufficient", f"calculation input x{k + 1} ({inp.get('label') or inp.get('value')}) "
                                             "has no usable evidence")
        checks["evidence_sufficient"] = ok

    # ---- arithmetic: the recorded result recomputed from the recorded inputs (deterministic)
    arith = arithmetic_check(answer.calculation, policy=calc_policy) if answer.calculation else \
        {"status": "not_applicable", "reason": "no calculation"}
    if has_value and arith["status"] == "failed":
        issue("arithmetic_check", arith.get("reason") or "the result does not follow from its inputs")

    # ---- attribute consistency (inch / mm)
    sc = size_consistency(req.attributes or {}, policy)
    if sc is not None:
        applicable.add("attributes_consistent")
        checks["attributes_consistent"] = sc["ok"]
        if not sc["ok"]:
            issue("attributes_consistent", sc["message"], "error" if has_value else "warning")

    # ---- inferred (vision model) values
    if has_value and calc_info.get("inferred") and policy.get("inferred_status"):
        issue("inferred", "value read by a vision model (inferred); engineer check required", "warning")
    extra_review: list[str] = []
    if calc_info.get("unit_assumed"):
        issue("unit_valid", "the source states no unit; the requirement's unit was assumed", "warning")
        from eidos.copilot.planner import planner_settings, unit_dimension

        _u, tdim = unit_dimension(req.unit_normalized or req.unit_raw, planner_settings()[0])
        import re as _re

        def _words(text) -> set[str]:
            return {_re.sub(r"[^A-Z0-9]", "", w) for w in str(text or "").upper().split()}

        toks = {_re.sub(r"[^A-Z0-9]", "", str(u).upper()) for u in (req.unit_raw, req.unit_normalized) if u} - {""}
        stated = any(toks & _words(e.source_text) for e in answer.evidence if e.role in ("support", "calc_input"))
        if has_value and not stated and tdim in set(policy.get("unit_assumed_review_dimensions")
                                                    or ["length", "area", "volume", "mass", "weight"]):
            extra_review.append("a physical quantity whose source states no unit: the unit was assumed")
    if has_value and policy.get("require_page_provenance", True) and not any(
            (e.role in ("support", "calc_input")) and (e.page_id or e.page_number) for e in answer.evidence) \
            and any(e.role in ("support", "calc_input") for e in answer.evidence):
        extra_review.append("no cited source has a page: the value cannot be traced to the document")
    # ---- explicit review reasons (a doubted unit; a value computed although no document states it)
    review_required = [str(x) for x in [*(calc_info.get("review_required") or []), *(prev.get("review_required") or []),
                                        *extra_review] if str(x).strip()]
    if has_value:
        for r in dict.fromkeys(review_required):
            issue("review_required", r, "warning")

    # ---- conflicts
    conflicts = list(calc_info.get("conflicts") or [])
    conflict = bool(conflicts)

    # ---- status
    failed = [c for c in CHECKS if checks[c] is False]
    if has_value and arith["status"] == "failed":
        failed.append("arithmetic_check")
    if prev.get("error"):
        status = "needs_review"
    elif not has_value:
        if conflict:
            status = "conflict"
        elif hard_calc_errors or any(i["check"] == "unit_valid" for i in issues):
            status = "needs_review"
        else:
            status = "not_found"
    elif conflict:
        status = "conflict"
    elif failed or review_required:
        status = "needs_review"
    elif calc_info.get("inferred") and policy.get("inferred_status"):
        status = str(policy["inferred_status"])
    else:
        status = (policy.get("status_by_basis") or {}).get(answer.basis or "", "needs_review")

    # ---- confidence
    confidence = None
    basis_info: dict = {}
    if has_value or status == "conflict":
        usable_support = [answer.evidence[c["index"]] for c in support if c["usable"]]
        if answer.calculation and answer.calculation.get("inputs"):
            strengths = []
            for inp in answer.calculation["inputs"]:
                idx = inp.get("evidence_index")
                if _input_citation(inp) is not None:  # constant / reference / attribute / cell input
                    strengths.append(_input_strength(inp, policy))
                elif idx is not None and 0 <= int(idx) < len(answer.evidence):
                    strengths.append(_strength(answer.evidence[int(idx)], policy))
                else:
                    strengths.append(0.0)
            source = min(strengths) * float(policy.get("factor_calculated", 0.95)) if strengths else 0.0
            basis_info["source"] = "weakest calc input"
        elif usable_support:
            source = max(_strength(e, policy) for e in usable_support)
            docs = {e.document_version_id or e.doc_number or e.page_id for e in usable_support}
            bonus = min(float(policy.get("corroboration_max", 0.1)),
                        float(policy.get("corroboration_bonus", 0.05)) * max(0, len(docs) - 1))
            source = min(1.0, source + bonus)
            basis_info.update({"source": "strongest source", "independent_documents": len(docs)})
        else:
            source = 0.0
        unknown = [c for c in applicable if checks[c] is None]
        conf = source * float(policy.get("factor_unknown_check", 0.9)) ** len(unknown) \
            * float(policy.get("factor_failed_check", 0.5)) ** len(failed)
        cap = (policy.get("status_caps") or {}).get(status)
        if cap is not None:
            conf = min(conf, float(cap))
        confidence = round(max(0.0, min(1.0, conf)), 2)
        basis_info.update({"source_strength": round(source, 2), "unknown_checks": sorted(unknown),
                           "failed_checks": failed})

    # ---- confidence factors (stored one by one; spec 10.2) + per-domain acceptance (ruleset copilot_status)
    scfg = _status_config()
    factors = confidence_factors(
        answer=answer, req=req, plan=plan, checks=checks, applicable=applicable, ev_checks=ev_checks,
        support=support, has_value=has_value, arith=arith["status"], hard_calc_errors=hard_calc_errors,
        calc_info=calc_info, conflicts=conflicts, review_required=review_required,
        source=basis_info.get("source_strength"), cfg=scfg)
    acceptance = _acceptance(req, policy, scfg)
    if status in ("supported", "calculated") and confidence is not None:
        if confidence < acceptance["min_confidence"]:
            status = "needs_review"
            issue("confidence", f"confidence {confidence} below {acceptance['min_confidence']}", "warning")
        else:
            low = [f"{k} {factors.get(k)} below {m}" for k, m in (acceptance.get("min_factors") or {}).items()
                   if m is not None and isinstance(factors.get(k), (int, float)) and factors[k] < float(m)]
            if low:
                status = "needs_review"
                issue("confidence", "; ".join(low), "warning")

    validation = {**{k: v for k, v in prev.items() if k not in CHECKS}, **checks,
                  "conflict": conflict, "conflicts": conflicts, "issues": issues, "evidence_checks": ev_checks,
                  "computed_status": status, "confidence_basis": basis_info,
                  "policy_version": policy.get("_version"), "location_names": names,
                  "arithmetic_check": arith["status"], "confidence_factors": factors, "acceptance": acceptance}
    out = answer.model_copy(update={"status": status, "validation": validation, "confidence": confidence})
    try:
        from eidos.copilot.status import spec_status

        out = out.model_copy(update={"validation": {**validation, "spec_status": spec_status(out, req, cfg=scfg)}})
    except Exception as e:  # noqa: BLE001 - the mapping is a view; it never fails validation
        log.debug("spec status unavailable: %s", e)
    return out


# ---------------------------------------------------------------------------------------------- confidence factors
def _status_config() -> dict:
    try:
        from eidos.copilot.status import status_config

        return status_config()
    except Exception as e:  # noqa: BLE001
        log.debug("copilot_status ruleset unavailable: %s", e)
        from eidos.copilot.status import STATUS_DEFAULTS

        return dict(STATUS_DEFAULTS)


def _acceptance(req: EngineeringRequirementModel, policy: dict, scfg: dict) -> dict:
    """{domain, min_confidence, min_factors, source}: the domain's acceptance thresholds (copilot_status
    acceptance.by_domain), else the ruleset-wide ones, else copilot_validation_policy.min_confidence (today)."""
    from eidos.copilot.status import domain_of

    acc = scfg.get("acceptance") or {}
    domain = domain_of(req, scfg)
    dom = (acc.get("by_domain") or {}).get(domain) or {} if domain else {}
    if dom.get("min_confidence") is not None:
        mc, src = float(dom["min_confidence"]), f"copilot_status.acceptance.by_domain.{domain}"
    elif acc.get("min_confidence") is not None:
        mc, src = float(acc["min_confidence"]), "copilot_status.acceptance"
    else:
        mc, src = float(policy.get("min_confidence", 0.4)), "copilot_validation_policy.min_confidence"
    return {"domain": domain, "min_confidence": mc, "min_factors": {**(acc.get("min_factors") or {}),
                                                                    **(dom.get("min_factors") or {})}, "source": src}


def _r(x: float | None) -> float | None:
    return None if x is None else round(max(0.0, min(1.0, float(x))), 2)


def confidence_factors(*, answer: EngineeringAnswerModel, req: EngineeringRequirementModel, plan: QueryPlan | None,
                       checks: dict, applicable: set, ev_checks: list[dict], support: list[dict], has_value: bool,
                       arith: str, hard_calc_errors: list, calc_info: dict, conflicts: list, review_required: list,
                       source: float | None, cfg: dict) -> dict:
    """The measurable confidence factors (0..1, None = not applicable), stored in validation["confidence_factors"]:

    evidence_completeness  value from a calculation: share of calc inputs with usable evidence or a citation;
                           direct value: 1 when >= 1 usable source supports it, else 0; no value: None
    evidence_relevance     share of the evidence items the adjudicator kept (roles in relevance_roles) among all
                           evidence items incl. rejected ones; None without evidence
    evidence_agreement     0 when the sources conflict; 1 when >= 1 usable source and no conflict; None otherwise
    source_quality         the confidence formula's source strength (strongest source / weakest calc input)
    retrieval_coverage     structured plan (Phase 4): share of the non-optional planned queries with >= 1 kept
                           evidence item (evidence extracted.query_id); legacy plan: share of the plan's retrieval
                           channels that produced kept evidence; None without a plan
    calculation_validation arithmetic re-check passed -> 1, failed or a hard calculation error -> 0, else None
    unit_validation        unit check passed -> 1, failed -> 0, unit assumed (source states none) ->
                           unit_assumed_score, unknown -> None
    ambiguity              unknown applicable checks / applicable checks (0 when all known); at least
                           ambiguity_flag_floor when the value is inferred (vision), doubted or computed although no
                           document states it; None when no check applies
    conflict_severity      0 without conflict; with numeric alternatives (max - min) / max(|max|, |min|); 1 when the
                           alternatives are not comparable numbers
    """
    fcfg = cfg.get("confidence_factors") or {}
    roles = set(fcfg.get("relevance_roles") or ["support", "calc_input"])
    usable_support = [c for c in support if c["usable"]]
    # completeness
    completeness = None
    calc = answer.calculation or {}
    if has_value:
        inputs = calc.get("inputs") or []
        if inputs:
            ok = 0
            for inp in inputs:
                cite = _input_citation(inp)
                if cite is not None:
                    ok += 1 if cite else 0
                    continue
                idx = inp.get("evidence_index")
                if idx is not None and 0 <= int(idx) < len(ev_checks) and ev_checks[int(idx)]["usable"]:
                    ok += 1
            completeness = ok / len(inputs)
        else:
            completeness = 1.0 if usable_support else 0.0
    # relevance
    relevance = (sum(1 for c in ev_checks if c["role"] in roles) / len(ev_checks)) if ev_checks else None
    # agreement
    if conflicts:
        agreement = 0.0
    elif usable_support or (has_value and completeness):
        agreement = 1.0
    else:
        agreement = None
    # coverage
    coverage = None
    if plan is not None:
        kept = [answer.evidence[c["index"]] for c in ev_checks if c["role"] in roles]
        queries = [q for q in (plan.queries or []) if not q.optional]
        if queries:
            hit = {str((e.extracted or {}).get("query_id")) for e in kept if (e.extracted or {}).get("query_id")}
            coverage = sum(1 for q in queries if q.id in hit) / len(queries)
        elif plan.strategy:
            methods = {p.strip() for e in kept for p in (e.retrieval_method or "").lower().split("+") if p.strip()}
            coverage = sum(1 for s in plan.strategy if s in methods) / len(plan.strategy)
    # calculation
    if arith == "failed" or hard_calc_errors:
        calc_v = 0.0
    elif arith == "passed":
        calc_v = 1.0
    else:
        calc_v = None
    # unit
    if checks.get("unit_valid") is True:
        unit_v = 1.0
    elif checks.get("unit_valid") is False:
        unit_v = 0.0
    else:
        unit_v = None
    if calc_info.get("unit_assumed") and unit_v != 0.0:
        unit_v = float(fcfg.get("unit_assumed_score", 0.5))
    # ambiguity
    ambiguity = None
    if applicable:
        ambiguity = sum(1 for c in applicable if checks.get(c) is None) / len(applicable)
    if has_value and (calc_info.get("inferred") or calc_info.get("unit_assumed") or review_required):
        ambiguity = max(ambiguity or 0.0, float(fcfg.get("ambiguity_flag_floor", 0.5)))
    # conflict severity
    severity = 0.0
    if conflicts:
        nums = []
        for c in conflicts:
            for v in (c.get("values") or []) if isinstance(c, dict) else []:
                x = v.get("value") if isinstance(v, dict) else v
                n = parse_number(x) if not isinstance(x, (int, float)) or isinstance(x, bool) else float(x)
                nums.append(n)
        if len(nums) >= 2 and all(n is not None for n in nums):
            hi, lo = max(nums), min(nums)
            den = max(abs(hi), abs(lo))
            severity = (hi - lo) / den if den else 0.0
        else:
            severity = 1.0
    return {"evidence_completeness": _r(completeness), "evidence_relevance": _r(relevance),
            "evidence_agreement": _r(agreement), "source_quality": _r(source), "retrieval_coverage": _r(coverage),
            "calculation_validation": _r(calc_v), "unit_validation": _r(unit_v), "ambiguity": _r(ambiguity),
            "conflict_severity": _r(severity)}
