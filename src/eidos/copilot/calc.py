"""Deterministic calculation: AdjudicationResult -> EngineeringAnswerModel (package R).

The LLM never computes a number here. Q's adjudication proposes candidates ({value, unit, evidence, basis, notes,
optional key/tag/ref/row, optional operation + inputs}); this module turns them into one answer:

- **direct_extraction**: one supported value. Several candidates that state the same value (after unit
  conversion, relative tolerance from the policy) corroborate each other and their evidence is merged; different
  values are a conflict (value None, the alternatives are recorded - never silently pick one).
- **aggregated**: the sum of DISTINCT records. Records are deduplicated by the first dedupe key the policy lists
  (key / tag / ref / row ...) or by the canonical reference of their first evidence. Each input keeps its value,
  unit and `evidence_index` (index into `answer.evidence`). Duplicates are listed, never summed twice.
- **calculated**: a deterministic formula over evidenced inputs (sum, difference, product, quotient, convert),
  e.g. count x unit weight or a length conversion; or an agent-planned expression (operation "expression",
  eidos.copilot.compute: dimension-checked, inputs from evidence / cells / attributes / configured constants). Units convert through W's unit registry
  (`eidos.copilot.units`) with the policy table as fallback; nothing converts across incompatible dimensions
  (MT <-> Nos is an error, not a number).
- **not_found**: value None. A missing quantity is never 0.

Findings the validator needs (conflicts, duplicate mismatches, conversion errors) go to `answer.validation["calc"]`.
`load_policy` reads the ruleset-driven policies (`config/seed/copilot/results.yaml`) for calc, validation and
write-back; code defaults below are identical, so a missing ruleset behaves the same.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import re
import threading
import time
from typing import Any

from eidos.copilot.contracts import (
    AdjudicationResult,
    EngineeringAnswerModel,
    EngineeringRequirementModel,
    EvidenceItem,
)

log = logging.getLogger("eidos.copilot.calc")

# ---------------------------------------------------------------------------------------------- policies
# Identical to config/seed/copilot/results.yaml (the DB ruleset wins key by key).
DEFAULTS: dict[str, dict] = {
    "copilot_calc_policy": {
        "dedupe_keys": ["key", "tag", "ref", "row", "source_row"],
        "operations": ["sum", "difference", "product", "quotient", "convert"],
        "same_value_rel_tol": 0.001,
        "round_digits": 6,
        # dimensions that multiply into another one (sorted, '*'-joined); count is dimensionless
        "product_dimensions": {"length*length": "area", "area*length": "volume",
                               "length*length*length": "volume"},
        "dimensionless": ["count", "ratio", "dimensionless"],
        # fallback unit table when the registry cannot convert: normalized (lower case) -> dimension, factor
        "units": {
            "m": {"dimension": "length", "factor": 1.0, "aliases": ["mtr", "mtrs", "rm", "rmt", "meter", "metre",
                                                                   "meters", "metres", "lm", "r.m", "rmtr"]},
            "mm": {"dimension": "length", "factor": 0.001, "aliases": ["millimeter", "millimetre"]},
            "cm": {"dimension": "length", "factor": 0.01, "aliases": []},
            "km": {"dimension": "length", "factor": 1000.0, "aliases": ["kms"]},
            "in": {"dimension": "length", "factor": 0.0254, "aliases": ["inch", "inches", '"']},
            "ft": {"dimension": "length", "factor": 0.3048, "aliases": ["feet", "foot"]},
            "m2": {"dimension": "area", "factor": 1.0, "aliases": ["sq.m", "sqm", "sq m", "m²", "sq.mtr", "smt"]},
            "m3": {"dimension": "volume", "factor": 1.0, "aliases": ["cu.m", "cum", "cub.m", "m³", "cu m"]},
            "kg": {"dimension": "mass", "factor": 1.0, "aliases": ["kgs", "kilogram", "kilograms"]},
            "t": {"dimension": "mass", "factor": 1000.0, "aliases": ["mt", "ton", "tons", "tonne", "tonnes"]},
            "nos": {"dimension": "count", "factor": 1.0, "aliases": ["no", "no.", "nos.", "number", "numbers",
                                                                     "ea", "each", "pcs", "pc"]},
            "set": {"dimension": "count", "factor": 1.0, "aliases": ["sets"]},
            "lot": {"dimension": "lump_sum", "factor": 1.0, "aliases": []},
            "ls": {"dimension": "lump_sum", "factor": 1.0, "aliases": ["l.s", "l.s.", "lumpsum", "lump sum"]},
        },
    },
    "copilot_validation_policy": {
        "location_dimension_kinds": ["location", "area", "tank"],
        "revision_dimension_kinds": ["revision"],
        "integer_dimensions": ["count"],
        "magnitude_bounds": {"count": 1000000, "length": 10000000, "area": 10000000, "volume": 10000000,
                             "mass": 100000000, "lump_sum": 1000},
        "usable_evidence_requires": ["page_id", "ref_id", "document_version_id"],  # any of these
        "status_by_basis": {"direct_extraction": "supported", "aggregated": "calculated",
                            "calculated": "calculated"},
        "inch_attributes": ["size_inch"],
        "mm_attributes": ["size_mm"],
        "nps_to_dn": {"0.5": 15, "0.75": 20, "1": 25, "1.25": 32, "1.5": 40, "2": 50, "2.5": 65, "3": 80,
                      "3.5": 90, "4": 100, "5": 125, "6": 150, "8": 200, "10": 250, "12": 300, "14": 350,
                      "16": 400, "18": 450, "20": 500, "22": 550, "24": 600, "26": 650, "28": 700, "30": 750,
                      "32": 800, "36": 900, "40": 1000, "42": 1050, "48": 1200},
        "size_rel_tol": 0.06,
        # confidence (see eidos.copilot.validation): source strength x check factors, capped per status, 2 dp
        "method_strength": {"doc_number": 0.9, "identifier": 0.9, "structured": 0.9, "docling_graph": 0.85, "graph": 0.8,
                            "table": 0.85, "lexical": 0.75, "text": 0.65, "visual": 0.55, "vlm": 0.6},
        "default_strength": 0.6,
        "corroboration_bonus": 0.05,
        "corroboration_max": 0.1,
        "factor_unknown_check": 0.9,
        "factor_failed_check": 0.5,
        "factor_calculated": 0.95,
        "status_caps": {"conflict": 0.3, "needs_review": 0.6},
        "min_confidence": 0.4,  # below -> needs_review
        "inferred_status": "needs_review",  # values read by a vision model (Q marks them inferred); null = off
        "bulk_approvable_statuses": ["supported", "calculated"],
    },
    "copilot_writeback": {
        "evidence_sheet_name": "Copilot Evidence",
        "comment_author": "Eidos Copilot",
        "comment_max_sources": 3,
        "comment_width": 320,
        "comment_height": 120,
        "approved_suffix": "_copilot",
        "draft_suffix": "_copilot_draft",
        "status_fills": {"approved": "C6EFCE", "supported": "DDEBF7", "calculated": "E2EFDA",
                         "needs_review": "FFEB9C", "conflict": "F8CBAD", "not_found": "D9D9D9",
                         "rejected": "BFBFBF", "pending": "FFFFFF"},
        "export_prefix": "copilot",
    },
}

_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_S = 5.0


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def clear_policy_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def load_policy(key: str, defaults: dict | None = None) -> dict:
    """Effective policy: code defaults deep-merged with the `then` blocks of the highest active ruleset version
    (rules in order); `defaults` replaces the code defaults for keys owned by another module (copilot_viewer).
    Adds `_version` (ruleset version, 0 = defaults only) and `_hash` (content hash, part of the
    answer-cache key). Cached for a few seconds per process; a DB problem falls back to the defaults."""
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL_S:
            return copy.deepcopy(hit[1])
    merged = copy.deepcopy(defaults if defaults is not None else DEFAULTS.get(key, {}))
    version = 0
    try:
        from sqlalchemy import select

        from eidos.db.models import ConfigRuleSet
        from eidos.db.session import session_scope

        with session_scope() as s:
            rs = s.scalar(select(ConfigRuleSet).where(ConfigRuleSet.ruleset_key == key,
                                                      ConfigRuleSet.active.is_(True))
                          .order_by(ConfigRuleSet.version.desc()).limit(1))
            if rs is not None:
                version = int(rs.version or 0)
                for r in rs.rules or []:
                    if isinstance(r, dict) and not r.get("when") and isinstance(r.get("then"), dict):
                        merged = _deep_merge(merged, r["then"])
    except Exception as e:  # noqa: BLE001 - policy reads must never break an answer
        log.debug("policy %s: defaults only (%s)", key, e)
    merged["_version"] = version
    merged["_hash"] = hashlib.sha256(json.dumps({k: v for k, v in merged.items() if not k.startswith("_")},
                                                sort_keys=True, default=str).encode()).hexdigest()[:16]
    with _CACHE_LOCK:
        _CACHE[key] = (now, merged)
    return copy.deepcopy(merged)


# ---------------------------------------------------------------------------------------------- units
class UnitError(ValueError):
    """Conversion across incompatible dimensions or with an unknown factor."""


def _clean_unit(raw: str | None) -> str:
    return re.sub(r"\s+", " ", str(raw or "").strip().lower()).rstrip(".") if raw else ""


def _policy_unit(raw: str | None, policy: dict) -> tuple[str | None, dict | None]:
    u = _clean_unit(raw)
    if not u:
        return None, None
    table = policy.get("units") or {}
    for name, info in table.items():
        names = {name.lower(), *(_clean_unit(a) for a in info.get("aliases") or [])}
        if u in names or u.replace(" ", "") in {n.replace(" ", "") for n in names}:
            return name, info
    return None, None


def unit_info(raw: str | None, policy: dict | None = None) -> tuple[str | None, str | None]:
    """(normalized unit, dimension) via W's registry, then the policy table. (None, None) when unknown."""
    if raw is None or not str(raw).strip():
        return None, None
    policy = policy if policy is not None else load_policy("copilot_calc_policy")
    norm = dim = None
    try:
        from eidos.copilot import units  # W

        res = units.normalize_unit(str(raw))
        if isinstance(res, tuple) and len(res) >= 2:
            norm, dim = res[0], res[1]
    except Exception as e:  # noqa: BLE001 - the registry may not be built yet
        log.debug("unit registry unavailable: %s", e)
    pname, pinfo = _policy_unit(norm or raw, policy)
    if pinfo is None and norm:
        pname, pinfo = _policy_unit(raw, policy)
    if not norm:
        norm = pname or str(raw).strip()
    if not dim and pinfo:
        dim = pinfo.get("dimension")
    return norm, dim


def _rate_parts(raw: str | None) -> tuple[str, str] | None:
    """'kg/m' -> ('kg', 'm'); None when the unit is not a rate."""
    if not raw or "/" not in str(raw):
        return None
    a, b = str(raw).split("/", 1)
    return (a.strip(), b.strip()) if a.strip() and b.strip() else None


def convert(value: float, from_unit: str | None, to_unit: str | None, policy: dict | None = None) -> float:
    """Convert `value` between units of the same dimension. Same or missing unit -> unchanged. Raises UnitError
    for incompatible dimensions or an unknown factor."""
    policy = policy if policy is not None else load_policy("copilot_calc_policy")
    if not from_unit or not to_unit:
        return value
    fn, fd = unit_info(from_unit, policy)
    tn, td = unit_info(to_unit, policy)
    if _clean_unit(fn) == _clean_unit(tn):
        return value
    if fd and td and fd != td:
        raise UnitError(f"cannot convert {from_unit} ({fd}) to {to_unit} ({td})")
    try:
        from eidos.copilot import units  # W

        conv = getattr(units, "convert", None)
        if conv is not None:
            out = conv(value, from_unit, to_unit)
            if isinstance(out, (int, float)) and not isinstance(out, bool):
                return float(out)
    except Exception as e:  # noqa: BLE001
        log.debug("registry conversion %s -> %s unavailable: %s", from_unit, to_unit, e)
    _, fi = _policy_unit(fn, policy)
    _, ti = _policy_unit(tn, policy)
    fi = fi or _policy_unit(from_unit, policy)[1]
    ti = ti or _policy_unit(to_unit, policy)[1]
    if not fi or not ti:
        raise UnitError(f"no conversion factor for {from_unit} -> {to_unit}")
    if fi.get("dimension") != ti.get("dimension"):
        raise UnitError(f"cannot convert {from_unit} ({fi.get('dimension')}) to {to_unit} ({ti.get('dimension')})")
    return value * float(fi["factor"]) / float(ti["factor"])


# ---------------------------------------------------------------------------------------------- values
_NUM = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?(?:[eE][-+]?\d+)?|[-+]?\.\d+")


def parse_number(v: Any) -> float | None:
    """Number from an int/float/numeric text ('1,234.5', '12 Nos'); None for blanks / text without a number.
    A blank is never 0."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else float(v)
    s = str(v).strip()
    if not s:
        return None
    m = _NUM.search(s)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def tidy(x: float, digits: int = 6) -> int | float:
    r = round(float(x), digits)
    return int(r) if r == int(r) and abs(r) < 1e15 else r


def _same(a: float, b: float, rel: float) -> bool:
    return math.isclose(a, b, rel_tol=rel, abs_tol=1e-9)


# ---------------------------------------------------------------------------------------------- evidence
def as_evidence(e: Any) -> EvidenceItem | None:
    if isinstance(e, EvidenceItem):
        return e
    if isinstance(e, dict):
        base = {k: None for k in ("ref_kind", "ref_id", "document_version_id", "page_id", "page_number")}
        try:
            return EvidenceItem(**{**base, **e})
        except Exception:  # noqa: BLE001
            return None
    return None


def evidence_key(e: EvidenceItem) -> str:
    """Canonical identity of one evidence unit (the same fact found by two channels counts once)."""
    if e.ref_id:
        return f"{e.ref_kind or ''}:{e.ref_id}"
    from eidos.ids import bbox_key

    return "|".join([str(e.document_version_id or ""), str(e.page_id or ""), str(e.region_id or ""),
                     bbox_key(e.bbox), (e.source_text or "")[:200]])


class _EvidenceList:
    def __init__(self) -> None:
        self.items: list[EvidenceItem] = []
        self._idx: dict[str, int] = {}

    def add(self, e: Any, role: str | None = None) -> int | None:
        ev = as_evidence(e)
        if ev is None:
            return None
        k = evidence_key(ev)
        if k in self._idx:
            i = self._idx[k]
            # a calc input or conflict role is more specific than plain support
            if role and role != "support" and self.items[i].role == "support":
                self.items[i] = self.items[i].model_copy(update={"role": role})
            return i
        if role:
            ev = ev.model_copy(update={"role": role})
        self._idx[k] = len(self.items)
        self.items.append(ev)
        return self._idx[k]

    def add_all(self, evs: Any, role: str | None = None) -> list[int]:
        out = []
        for e in evs or []:
            i = self.add(e, role)
            if i is not None:
                out.append(i)
        return out


# ---------------------------------------------------------------------------------------------- compute
def _req(req: Any) -> EngineeringRequirementModel:
    return req if isinstance(req, EngineeringRequirementModel) else EngineeringRequirementModel(**req)


def _adj(adj: Any) -> AdjudicationResult:
    return adj if isinstance(adj, AdjudicationResult) else AdjudicationResult(**adj)


def target_unit(req: EngineeringRequirementModel) -> str | None:
    return req.unit_normalized or req.unit_raw


def _dedupe_key(c: dict, policy: dict, evs: list[EvidenceItem]) -> str | None:
    if c.get("line_key"):  # a validated component: one printed line of an evidence item
        return "line:" + str(c["line_key"])
    for k in policy.get("dedupe_keys") or []:
        v = c.get(k)
        if v not in (None, ""):
            return f"{k}:{str(v).strip().upper()}"
    for e in evs:
        return "ev:" + evidence_key(e)
    return None


def _not_found(req, adj, ev: _EvidenceList, reason: str, calc_info: dict) -> EngineeringAnswerModel:
    return EngineeringAnswerModel(requirement_id=req.id, value=None, status="not_found", basis="not_found",
                                  evidence=ev.items, calculation=None, validation={"calc": calc_info},
                                  confidence=None, reasoning=reason)


def compute(req: Any, adjudication: Any, *, policy: dict | None = None) -> EngineeringAnswerModel:
    """AdjudicationResult -> EngineeringAnswerModel (status `pending` until validation.validate sets it).
    Calculated / aggregated answers carry `validation.arithmetic_check` (the result recomputed from its inputs)."""
    ans = _compute(req, adjudication, policy=policy)
    if ans.calculation:
        chk = arithmetic_check(ans.calculation, policy=policy)
        v = dict(ans.validation or {})
        v["arithmetic_check"] = chk["status"]
        v.setdefault("calc", {})["arithmetic"] = chk
        ans = ans.model_copy(update={"validation": v})
    return ans


def _compute(req: Any, adjudication: Any, *, policy: dict | None = None) -> EngineeringAnswerModel:
    req = _req(req)
    adj = _adj(adjudication)
    policy = policy if policy is not None else load_policy("copilot_calc_policy")
    rel = float(policy.get("same_value_rel_tol") or 0.001)
    digits = int(policy.get("round_digits") or 6)
    ev = _EvidenceList()
    info: dict = {"conflicts": list(adj.conflicts or []), "errors": [], "duplicates": [],
                  "missing_fields": list(adj.missing_fields or []), "insufficient": bool(adj.insufficient),
                  "policy_version": policy.get("_version"), "alternatives": []}
    for c in adj.conflicts or []:  # conflicting evidence is kept with its role
        if isinstance(c, dict):
            ev.add_all(c.get("evidence"), "conflict")

    cands: list[dict] = []
    for c in adj.candidates or []:
        if not isinstance(c, dict):
            continue
        basis = c.get("basis") or "direct_extraction"
        if basis == "calculated" and c.get("inputs") or c.get("value") is not None and str(c.get("value")).strip() != "":
            cands.append(c)
        else:  # a candidate without a value: keep its evidence, it does not count
            ev.add_all(c.get("evidence"))
    if not cands:
        return _not_found(req, adj, ev, "no candidate value in the evidence" +
                          (f"; missing: {', '.join(adj.missing_fields)}" if adj.missing_fields else ""), info)

    norm: list[dict] = []
    for c in cands:
        if not c.get("unit") and c.get("unit_assumed"):  # Q: the source states no unit; the requirement's assumed
            c = {**c, "unit": c["unit_assumed"]}
            info["unit_assumed"] = True
        if c.get("status") == "inferred":  # Q: read by a vision model, not extracted text
            info["inferred"] = True
        for r in c.get("review") or []:  # Q: the model doubts the unit -> engineer review, never `supported`
            if r not in info.setdefault("review_required", []):
                info["review_required"].append(r)
        norm.append(c)
    cands = norm
    tunit = target_unit(req)
    calculated = [c for c in cands if (c.get("basis") or "") == "calculated"]
    aggregated = [c for c in cands if (c.get("basis") or "") == "aggregated"]
    if calculated:
        for c in cands:
            if c not in calculated:
                ev.add_all(c.get("evidence"))
        return _calculated(req, calculated, ev, info, policy, tunit, rel, digits)
    if aggregated:
        for c in cands:
            if c not in aggregated:
                ev.add_all(c.get("evidence"))
        return _aggregated(req, aggregated, ev, info, policy, tunit, rel, digits)
    return _direct(req, cands, ev, info, policy, tunit, rel, digits)


def _to_target(value: float, unit: str | None, tunit: str | None, policy: dict, info: dict) -> tuple[float, str | None]:
    """Convert into the requirement's unit when possible; incompatible -> keep the source unit and record it."""
    if not tunit or not unit:
        return value, unit or tunit
    try:
        return convert(value, unit, tunit, policy), tunit
    except UnitError as e:
        info["errors"].append({"kind": "unit", "message": str(e), "from": unit, "to": tunit})
        return value, unit


def _direct(req, cands, ev, info, policy, tunit, rel, digits) -> EngineeringAnswerModel:
    groups: list[dict] = []  # {value, unit, evidence_indexes, numeric}
    for c in cands:
        idxs = ev.add_all(c.get("evidence"), "support")
        num = parse_number(c.get("value"))
        if num is None:  # textual answer (attribute intent): exact text match groups
            val, unit = str(c.get("value")).strip(), c.get("unit")
            g = next((g for g in groups if not g["numeric"] and g["value"].lower() == val.lower()), None)
        else:
            val, unit = _to_target(num, c.get("unit"), tunit, policy, info)
            g = next((g for g in groups if g["numeric"] and _clean_unit(g["unit"]) == _clean_unit(unit)
                      and _same(g["value"], val, rel)), None)
        if g is None:
            groups.append({"value": val, "unit": unit, "evidence_indexes": idxs, "numeric": num is not None,
                           "notes": [c.get("notes")] if c.get("notes") else []})
        else:
            g["evidence_indexes"] = sorted(set(g["evidence_indexes"]) | set(idxs))
            if c.get("notes"):
                g["notes"].append(c.get("notes"))
    if len(groups) > 1:
        info["alternatives"] = [{"value": tidy(g["value"], digits) if g["numeric"] else g["value"],
                                 "unit": g["unit"], "evidence_indexes": g["evidence_indexes"]} for g in groups]
        info["conflicts"].append({"kind": "different_values", "values": info["alternatives"]})
        return EngineeringAnswerModel(
            requirement_id=req.id, value=None, status="pending", basis="direct_extraction", evidence=ev.items,
            calculation=None, validation={"calc": info}, confidence=None,
            reasoning=f"{len(groups)} sources state different values; engineer review required")
    g = groups[0]
    value = tidy(g["value"], digits) if g["numeric"] else g["value"]
    n = len(g["evidence_indexes"])
    info["corroborating_sources"] = n
    return EngineeringAnswerModel(
        requirement_id=req.id, value={"value": value, "unit": g["unit"]}, status="pending",
        basis="direct_extraction", evidence=ev.items, calculation=None, validation={"calc": info},
        confidence=None,
        reasoning=f"stated directly in {n} source{'s' if n != 1 else ''}" +
                  (f"; {'; '.join(str(x) for x in g['notes'][:2])}" if g["notes"] else ""))


_NUM_RX = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _printed_count(value: Any, text: str | None) -> int:
    """How often a number is printed in the evidence text (at least 1: the component was validated by Q)."""
    v = parse_number(value)
    if v is None or not text:
        return 1
    n = 0
    for m in _NUM_RX.finditer(text):
        try:
            if abs(float(m.group(0).replace(",", "")) - v) <= max(1e-9, abs(v) * 1e-6):
                n += 1
        except ValueError:
            continue
    return max(n, 1)


def _expand_components(cands: list[dict]) -> list[dict]:
    """Q's aggregated candidate carries `components` [{value, unit, handle, evidence_index}] (indexes into the
    candidate's evidence): one record per component, deduplicated (defensively) by the evidence reference."""
    out = []
    for c in cands:
        comps = c.get("components") or []
        if not comps:
            out.append(c)
            continue
        own = c.get("evidence") or []
        seen_lines: dict[tuple, int] = {}
        for comp in comps:
            if not isinstance(comp, dict):
                continue
            j = comp.get("evidence_index")
            evs = [own[j]] if isinstance(j, int) and 0 <= j < len(own) else []
            # several components may come from one evidence item (one per printed BOM / schedule line); Q has
            # checked each value is printed there as often as it is used, so the dedupe key is the printed line
            # (evidence + value + occurrence), not the evidence item alone
            e0 = as_evidence(evs[0]) if evs else None
            ev_key = evidence_key(e0) if e0 is not None else None
            line = (ev_key, str(comp.get("value")))
            n = seen_lines[line] = seen_lines.get(line, 0) + 1
            rec = {"value": comp.get("value"), "unit": comp.get("unit") or c.get("unit"), "evidence": evs,
                   "basis": "aggregated", "label": comp.get("handle") or comp.get("label")}
            if ev_key is not None:  # beyond the printed count the key repeats -> counted once (duplicate)
                printed = _printed_count(comp.get("value"), getattr(e0, "source_text", None))
                rec["line_key"] = f"{ev_key}#{comp.get('value')}#{min(n, printed)}"
            out.append(rec)
    return out


def _aggregated(req, cands, ev, info, policy, tunit, rel, digits) -> EngineeringAnswerModel:
    cands = _expand_components(cands)
    seen: dict[str, dict] = {}
    inputs: list[dict] = []
    total = 0.0
    out_unit = tunit
    for c in cands:
        evs = [x for x in (as_evidence(e) for e in c.get("evidence") or []) if x is not None]
        idxs = ev.add_all(evs, "calc_input")
        num = parse_number(c.get("value"))
        key = _dedupe_key(c, policy, evs)
        if num is None:
            info["errors"].append({"kind": "non_numeric", "message": f"record {key or '?'} has no number",
                                   "value": c.get("value")})
            continue
        try:
            conv = convert(num, c.get("unit"), tunit, policy) if (tunit and c.get("unit")) else num
            unit = tunit if (tunit and c.get("unit")) else (c.get("unit") or tunit)
        except UnitError as e:
            info["errors"].append({"kind": "unit", "message": str(e), "from": c.get("unit"), "to": tunit})
            conv, unit = num, c.get("unit")
        if out_unit is None:
            out_unit = unit
        elif unit and _clean_unit(unit) != _clean_unit(out_unit):
            try:
                conv = convert(conv, unit, out_unit, policy)
            except UnitError as e:
                info["errors"].append({"kind": "unit", "message": f"cannot aggregate: {e}"})
                continue
        if key is not None and key in seen:
            prev = seen[key]
            dup = {"key": key, "value": tidy(num, digits), "unit": c.get("unit"), "evidence_indexes": idxs,
                   "kept_input": prev["index"]}
            if not _same(prev["converted"], conv, rel):
                dup["mismatch"] = True
                info["conflicts"].append({"kind": "duplicate_mismatch", "key": key,
                                          "values": [tidy(prev["converted"], digits), tidy(conv, digits)]})
            info["duplicates"].append(dup)
            continue
        item = {"value": tidy(num, digits), "unit": c.get("unit"), "converted_value": tidy(conv, digits),
                "converted_unit": out_unit, "key": key, "evidence_index": idxs[0] if idxs else None,
                "evidence_indexes": idxs, "label": c.get("label") or c.get("tag") or c.get("ref")}
        seen[key or f"#{len(inputs)}"] = {"index": len(inputs), "converted": conv}
        inputs.append(item)
        total += conv
    if not inputs:
        return _not_found(req, None, ev, "no numeric records to aggregate", info)
    calc = {"operation": "sum", "formula": " + ".join(f"x{i + 1}" for i in range(len(inputs))),
            "inputs": inputs, "result": {"value": tidy(total, digits), "unit": out_unit},
            "duplicates_dropped": len(info["duplicates"])}
    return EngineeringAnswerModel(
        requirement_id=req.id, value={"value": tidy(total, digits), "unit": out_unit}, status="pending",
        basis="aggregated", evidence=ev.items, calculation=calc, validation={"calc": info}, confidence=None,
        reasoning=f"sum of {len(inputs)} distinct record(s)" +
                  (f"; {len(info['duplicates'])} duplicate(s) counted once" if info["duplicates"] else ""))


def _dims_of(unit: str | None, policy: dict) -> tuple[list[str], list[str]]:
    """(numerator dims, denominator dims) of a unit; count / dimensionless are dropped."""
    skip = set(policy.get("dimensionless") or [])
    rate = _rate_parts(unit)
    parts = [rate[0]] if rate else [unit]
    den = [rate[1]] if rate else []
    num_d = [d for d in (unit_info(p, policy)[1] for p in parts) if d and d not in skip]
    den_d = [d for d in (unit_info(p, policy)[1] for p in den) if d and d not in skip]
    return num_d, den_d


def _base_unit(dim: str | None, policy: dict) -> str | None:
    for name, info in (policy.get("units") or {}).items():
        if info.get("dimension") == dim and float(info.get("factor") or 0) == 1.0:
            return name
    return None


def _to_base(value: float, unit: str | None, policy: dict) -> float:
    """Value in the base unit of its dimension (rates: numerator base per denominator base)."""
    if not unit:
        return value
    rate = _rate_parts(unit)
    parts = [(rate[0], 1), (rate[1], -1)] if rate else [(unit, 1)]
    out = value
    for u, sign in parts:
        _, d = unit_info(u, policy)
        if not d or d in (policy.get("dimensionless") or []):
            continue
        base = _base_unit(d, policy)
        if not base:
            raise UnitError(f"no base unit for {d}")
        f = convert(1.0, u, base, policy)
        out = out * f if sign > 0 else out / f
    return out


def _calculated(req, cands, ev, info, policy, tunit, rel, digits) -> EngineeringAnswerModel:
    results = []
    for c in cands:
        try:
            results.append(_evaluate(c, ev, info, policy, tunit, digits))
        except UnitError as e:
            info["errors"].append({"kind": "calc", "message": str(e)})
        except (ValueError, ZeroDivisionError, TypeError) as e:
            info["errors"].append({"kind": "calc", "message": f"{type(e).__name__}: {e}"})
    if not results:
        return _not_found(req, None, ev, "calculation could not be evaluated: " +
                          "; ".join(x["message"] for x in info["errors"][-3:]), info)
    first = results[0]
    others = [r for r in results[1:] if not (_clean_unit(r["result"]["unit"]) == _clean_unit(first["result"]["unit"])
                                              and _same(r["result"]["value"], first["result"]["value"], rel))]
    if others:
        info["alternatives"] = [r["result"] for r in results]
        info["conflicts"].append({"kind": "different_calculations", "values": info["alternatives"]})
        return EngineeringAnswerModel(requirement_id=req.id, value=None, status="pending", basis="calculated",
                                      evidence=ev.items, calculation=first, validation={"calc": info},
                                      confidence=None, reasoning="calculations disagree; engineer review required")
    return EngineeringAnswerModel(requirement_id=req.id, value=dict(first["result"]), status="pending",
                                  basis="calculated", evidence=ev.items, calculation=first,
                                  validation={"calc": info}, confidence=None,
                                  reasoning=f"calculated: {first['formula']}")


def _evaluate(c: dict, ev: _EvidenceList, info: dict, policy: dict, tunit: str | None, digits: int) -> dict:
    op = (c.get("operation") or c.get("formula_kind") or "").lower() or None
    if op == "expression":  # an agent-planned computation: dimension-checked evaluation (eidos.copilot.compute)
        from eidos.copilot import compute

        return compute.evaluate_candidate(c, ev, info, tunit, digits)
    allowed = set(policy.get("operations") or [])
    raw_inputs = c.get("inputs") or []
    inputs: list[dict] = []
    for i, x in enumerate(raw_inputs):
        if not isinstance(x, dict):
            raise TypeError(f"input {i + 1} is not an object")
        num = parse_number(x.get("value"))
        if num is None:
            raise ValueError(f"input {i + 1} ({x.get('label') or '?'}) has no numeric value")
        evs = x.get("evidence") or []
        idxs = ev.add_all(evs, "calc_input")
        if not idxs and isinstance(x.get("evidence_index"), int):
            # index into the candidate's own evidence list
            own = c.get("evidence") or []
            j = x["evidence_index"]
            if 0 <= j < len(own):
                k = ev.add(own[j], "calc_input")
                idxs = [k] if k is not None else []
        inputs.append({"value": num, "unit": x.get("unit"), "label": x.get("label"),
                       "evidence_index": idxs[0] if idxs else None, "evidence_indexes": idxs})
    ev.add_all(c.get("evidence"), "calc_input")
    if not inputs:
        raise ValueError("calculation without inputs")
    if op is None:
        op = "product" if len(inputs) > 1 else "convert"
    if op not in allowed:
        raise ValueError(f"operation {op!r} is not allowed by the calc policy")
    out_unit = c.get("unit") or tunit
    if op in ("sum", "difference"):
        base = out_unit or inputs[0]["unit"]
        vals = [convert(x["value"], x["unit"], base, policy) if (x["unit"] and base) else x["value"]
                for x in inputs]
        result = sum(vals) if op == "sum" else vals[0] - sum(vals[1:])
        res_unit = base
        formula = (" + " if op == "sum" else " - ").join(f"x{i + 1}" for i in range(len(inputs)))
    elif op == "convert":
        if len(inputs) != 1:
            raise ValueError("convert takes one input")
        x = inputs[0]
        result = convert(x["value"], x["unit"], out_unit, policy) if (x["unit"] and out_unit) else x["value"]
        res_unit = out_unit or x["unit"]
        formula = f"convert(x1, {x['unit']} -> {res_unit})"
    elif op == "quotient":
        if len(inputs) != 2:
            raise ValueError("quotient takes two inputs")
        a, b = inputs
        if a["unit"] and b["unit"] and unit_info(a["unit"], policy)[1] == unit_info(b["unit"], policy)[1]:
            bv = convert(b["value"], b["unit"], a["unit"], policy)
        else:
            bv = b["value"]
        if bv == 0:
            raise ZeroDivisionError("division by zero")
        result, res_unit, formula = a["value"] / bv, out_unit, "x1 / x2"
    else:  # product: count x unit weight, length x length, rate x quantity ...
        # every factor goes to the base unit of its dimension (factor 1 in the unit table) first, so 4 m x 2500 mm
        # = 10 m2; a rate (kg/m) converts numerator and denominator; the result converts from the base unit of
        # the result dimension into the requested unit
        num_dims: list[str] = []
        den_dims: list[str] = []
        values = []
        for x in inputs:
            nd, dd = _dims_of(x["unit"], policy)
            num_dims += nd
            den_dims += dd
            values.append(_to_base(x["value"], x["unit"], policy))
        for d in den_dims:
            if d in num_dims:
                num_dims.remove(d)
            else:
                raise UnitError(f"rate denominator {d} has no matching input")
        dims = sorted(num_dims)
        if not dims:
            res_dim = "count"
        elif len(dims) == 1:
            res_dim = dims[0]
        else:
            res_dim = (policy.get("product_dimensions") or {}).get("*".join(dims))
            if not res_dim:
                raise UnitError(f"product across incompatible dimensions: {' x '.join(dims)}")
        _, od = unit_info(out_unit, policy)
        if out_unit and od and od != res_dim and not (res_dim == "count" and od in (policy.get("dimensionless") or [])):
            raise UnitError(f"product gives {res_dim}, not {od} ({out_unit})")
        result = math.prod(values)
        base = _base_unit(res_dim, policy)
        if out_unit and base and od == res_dim:
            result = convert(result, base, out_unit, policy)
        res_unit = out_unit or base
        formula = " x ".join(f"x{i + 1}" for i in range(len(inputs)))
    final, final_unit = result, res_unit
    if tunit and res_unit and _clean_unit(tunit) != _clean_unit(res_unit):
        final, final_unit = _to_target(result, res_unit, tunit, policy, info)
    claimed = parse_number(c.get("value"))
    out = {"operation": op, "formula": formula,
           "inputs": [{**x, "value": tidy(x["value"], digits)} for x in inputs],
           "result": {"value": tidy(final, digits), "unit": final_unit}, "output_unit": out_unit}
    if claimed is not None and not _same(claimed, final, 0.01) and not _same(claimed, result, 0.01):
        out["claimed_value"] = claimed  # the model's own number differs: the deterministic result wins
        info["errors"].append({"kind": "claimed_value_mismatch", "message":
                               f"adjudication claimed {claimed}, calculation gives {tidy(final, digits)}",
                               "severity": "warning"})
    return out


# ---------------------------------------------------------------------------------------------- arithmetic check
def arithmetic_check(calculation: dict | None, *, policy: dict | None = None) -> dict:
    """Recompute a calculation's result from its recorded inputs (never from the model's claim).

    -> {status: passed | failed | not_applicable, recomputed, result, reason}. Sums (aggregated answers) add the
    inputs' converted values after re-deriving each conversion from value + unit; every other operation is
    re-evaluated through the same deterministic evaluator with the recorded output unit."""
    if not isinstance(calculation, dict) or not calculation.get("inputs"):
        return {"status": "not_applicable", "recomputed": None, "result": None, "reason": "no calculation"}
    policy = policy if policy is not None else load_policy("copilot_calc_policy")
    digits = int(policy.get("round_digits") or 6)
    result = calculation.get("result") or {}
    claimed = parse_number(result.get("value"))
    if claimed is None:
        return {"status": "not_applicable", "recomputed": None, "result": None, "reason": "no result value"}
    runit = result.get("unit")
    op = (calculation.get("operation") or "").lower()
    inputs = [x for x in calculation.get("inputs") or [] if isinstance(x, dict)]
    try:
        if op == "expression":
            from eidos.copilot import compute

            recomputed = compute.recompute(calculation)
        elif op == "sum" and any("converted_value" in x for x in inputs):
            total = 0.0
            for x in inputs:
                num = parse_number(x.get("value"))
                if num is None:
                    raise ValueError(f"input {x.get('label') or '?'} has no number")
                conv = num
                if x.get("unit") and runit:
                    try:
                        conv = convert(num, x["unit"], runit, policy)
                    except UnitError:
                        conv = parse_number(x.get("converted_value"))
                        if conv is None:
                            raise
                total += conv
            recomputed = tidy(total, digits)
        else:
            cand = {"operation": op or None, "unit": calculation.get("output_unit") or runit,
                    "inputs": [{"value": x.get("value"), "unit": x.get("unit"), "label": x.get("label")}
                               for x in inputs]}
            out = _evaluate(cand, _EvidenceList(), {"errors": []}, policy, runit, digits)
            recomputed = (out.get("result") or {}).get("value")
    except (UnitError, ValueError, TypeError, ZeroDivisionError) as e:
        return {"status": "failed", "recomputed": None, "result": claimed, "reason": f"{type(e).__name__}: {e}"}
    ok = recomputed is not None and math.isclose(float(recomputed), claimed, rel_tol=1e-6,
                                                 abs_tol=10 ** -digits)
    return {"status": "passed" if ok else "failed", "recomputed": recomputed, "result": claimed,
            "reason": None if ok else f"recomputed {recomputed} from the inputs, recorded {claimed}"}
