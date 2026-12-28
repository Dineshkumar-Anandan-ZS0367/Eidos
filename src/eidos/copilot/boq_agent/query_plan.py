"""Agent A (orchestrator) - the row's retrieval plan: 5-10 description-specific queries over categories Q1..Q10.

    plan = plan_row(row, target_fields=["qty", "scope_of_supply"], client=None)   # RowQueryPlan

1. Slots from the row: {item} (the description's own words; short descriptions borrow their parent's words, e.g.
   "33000 Volts" under "caution boards"), {spec} (size / rating / type tokens kept verbatim: "1C X 630 SQ.MM",
   "33 KV"), {label} (a short label row naming the item, "LED-3"), {parent}, {section} (headings), section-profile
   vocabulary ({section_terms}, {evidence_types}, {drawing_terms}) and document identifiers in the text.
2. Each category template is filled; a category that serves none of the requested fields is NOT planned and is
   recorded with the reason ("no requested field among unit_rate, total_amount").
3. Queries with the same words (any order) are merged (workers and fields united); fallback templates top the plan
   up to queries.min, the plan is capped at queries.max.
4. Optional: one structured model call rewrites weak texts / adds at most max_model_queries queries. Rewrites that
   drop a spec token or name no item word are rejected; the deterministic plan stands when the model fails.

The number of queries is never a measure of retrieval quality: the evaluator judges evidence, not query counts.
"""

from __future__ import annotations

import json
import logging
import re

from eidos.copilot import caches
from eidos.copilot.boq_agent import config as bcfg
from eidos.copilot.boq_agent import prompts
from eidos.copilot.boq_agent.rows import BoqRow
from eidos.copilot.boq_agent.state import CategoryQuery, RowQueryPlan

log = logging.getLogger(__name__)

PLAN_VERSION = 1


def _words_key(text: str) -> frozenset:
    return frozenset(caches.norm_text(text).replace("_", " ").split())


def _dedupe_words(text: str, max_chars: int) -> str:
    seen: set[str] = set()
    out: list[str] = []
    for w in str(text or "").split():
        k = w.upper().strip(",;:")
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(w)
    t = " ".join(out)
    return t if len(t) <= max_chars else t[:max_chars].rsplit(" ", 1)[0]


def _own_item_words(row: BoqRow, qcfg: dict) -> list[str]:
    """The row's own item words: alphabetic words of its description without unit words and size / rating tokens."""
    from eidos.copilot import planner

    spec = planner.spec_tokens(row.description or "", qcfg.get("spec_token_patterns"))
    compact = [re.sub(r"[^A-Z0-9]", "", t.upper()) for t in spec]
    unit_words = {str(w).upper() for w in qcfg.get("unit_words") or []}
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-]{2,}", row.description or ""):
        k = w.upper()
        if k in unit_words or any(k in c for c in compact):
            continue
        out.append(k)
    return out


def section_profile(row: BoqRow, qcfg: dict) -> dict:
    """The row's section profile.

    Texts in order: the row's own text (label, description), then its parents nearest first - except when the row's
    own text names no item (fewer than `parent_words_when_item_below` words: "1C X 630 sq.mm, A2XFY" under
    "Termination of ... cables", "M20x1.5" under "Supply of Cable Glands"): then
    a row naming no item looks at its parents (nearest first) before its own size text. Specific patterns (`match`)
    are tried on every text before generic ones (`weak`: "sq.mm", "cables"). Within one text the profile matching
    EARLIEST wins - a description names its item first ("Supply of XLPE ... power cables ... laid in cable trays";
    "Supply of Cable Glands ... Earth Tag"); ties: list order."""
    own = " ".join(x for x in (row.item_label, row.description) if x)
    parents = [str(p) for p in reversed(row.parent_context or []) if p]
    if parents and len(_own_item_words(row, qcfg)) < int(qcfg.get("parent_words_when_item_below") or 3):
        texts = [*parents, own]
    else:
        texts = [own, *parents]
    sections = list(qcfg.get("sections") or [])

    def first(patterns, text: str) -> int | None:
        pos = None
        for p in patterns or []:
            try:
                m = re.search(p, text, re.IGNORECASE)
            except re.error:
                continue
            if m is not None and (pos is None or m.start() < pos):
                pos = m.start()
        return pos

    for kind in ("match", "weak"):
        for text in texts:
            best, best_pos = None, None
            for sp in sections:
                pos = first(sp.get(kind), text)
                if pos is not None and (best_pos is None or pos < best_pos):
                    best, best_pos = sp, pos
            if best is not None:
                return best
    return dict(qcfg.get("default_section") or {"section": "general"})


def _req_view(row: BoqRow):
    """A requirement-like model of the row for the planner's word helpers (first field's requirement)."""
    for f in ("qty", *row.fields):
        r = row.requirement(f)
        if r is not None:
            return r
    raise ValueError(f"row {row.row} has no requirement")


def slots(row: BoqRow, qcfg: dict) -> dict:
    from eidos.copilot import planner

    dcfg, _ = planner.decomposition_settings()
    req = _req_view(row)
    spec = planner.spec_tokens(" ".join(x for x in (row.description,) if x), qcfg.get("spec_token_patterns"))
    spec = spec[: int(qcfg.get("max_spec_tokens") or 4)]
    compact = [re.sub(r"[^A-Z0-9]", "", t.upper()) for t in spec]
    unit_words = {str(w).upper() for w in qcfg.get("unit_words") or []}

    def clean(words: list[str]) -> list[str]:
        """Item words without size / rating fragments ("SQ", "MM", "KV", "XFY" of "1C X 630 SQ.MM 33 KV A2XFY")."""
        out = []
        for w in words:
            k = re.sub(r"[^A-Z0-9]", "", w.upper())
            if not k or k in unit_words or any(k in c for c in compact):
                continue
            out.append(w.upper())
        return out

    def head_words(text: str | None) -> list[str]:
        if not text:
            return []
        r = req.model_copy(update={"description_raw": text, "description_normalized": None, "parent_context": []})
        # subject_terms drops digits: give back the whole word of a letters+digits name ("CO2", not "CO")
        whole = {re.sub(r"\d", "", t.upper()): t.upper() for t in re.findall(r"\b[A-Za-z]{2,}\d+\b", text)}
        return clean([whole.get(w.upper(), w) for w in planner.subject_terms(r, dcfg, with_parents=False)])

    own = head_words(row.description)
    parent_words = head_words(row.parent_description)
    max_words = int(dcfg.get("max_subject_words") or 8)
    words = list(own)
    need = int(qcfg.get("parent_words_when_item_below") or 3)
    if len(own) < need:  # "1C X 630 sq.mm": a parent names the item - the nearest short heading first
        # ("HV POWER CABLE"), a long specification paragraph only when no heading names it
        hmax = int(qcfg.get("parent_heading_max_words") or 6)
        parents = [str(p) for p in reversed(row.parent_context or []) if p]
        for p in [*[p for p in parents if len(p.split()) <= hmax], *[p for p in parents if len(p.split()) > hmax]]:
            words += [w for w in head_words(p) if w not in words]
            if len(words) >= need:
                break
    item = " ".join(dict.fromkeys(words[:max_words]))
    parent = " ".join(parent_words)

    def head(text: str | None) -> str:
        return " ".join(head_words(text))

    section = head(row.parent_section) if row.parent_section and row.parent_section != row.parent_description else ""
    pcfg, _ = planner.planner_settings()
    try:
        ids, _notes = planner.extract_identifiers([row.description, *(row.parent_context or [])], pcfg)
    except Exception:  # noqa: BLE001
        ids = []
    prof = section_profile(row, qcfg)
    return {"item": item, "spec": " ".join(spec), "spec_tokens": spec, "label": row.item_label or "",
            "parent": parent, "section": section, "section_name": prof.get("section") or "general",
            "section_terms": prof.get("terms") or "", "evidence_types": prof.get("evidence_types") or "",
            "drawing_terms": prof.get("drawing_terms") or "", "identifiers": " ".join(ids[:3]),
            "identifier_list": ids[:3], "unit": row.unit_raw or ""}


def _applies(cat_fields: list[str], targets: list[str]) -> list[str]:
    if "*" in (cat_fields or []):
        return list(targets)
    return [f for f in targets if f in (cat_fields or [])]


def _query_id(row: BoqRow, category: str, round_no: int, n: int) -> str:
    return f"{row.boq_item_id[:8]}:{category}.{round_no}.{n}"


def deterministic_plan(row: BoqRow, target_fields: list[str], qcfg: dict, acfg: dict) -> RowQueryPlan:
    from eidos.copilot.planner import _fill

    s = slots(row, qcfg)
    qset = acfg.get("queries") or {}
    max_chars = int(qset.get("max_text_chars") or 240)
    queries: list[CategoryQuery] = []
    na: list[dict] = []
    by_key: dict[frozenset, CategoryQuery] = {}

    def add(tpl: dict, source: str) -> bool:
        fields = _applies(tpl.get("fields") or [], target_fields)
        if not fields:
            return False
        text = _dedupe_words(_fill(tpl.get("text") or "", s), max_chars)
        if not text or not (_words_key(text) - _words_key(_fill(tpl.get("text") or "", {}))):
            return False  # every slot empty: only the template's own words
        k = _words_key(text)
        if k in by_key:  # the same question: one query, workers and fields united
            q = by_key[k]
            q.workers = list(dict.fromkeys([*q.workers, *tpl.get("workers", [])]))
            q.target_fields = list(dict.fromkeys([*q.target_fields, *fields]))
            return False
        q = CategoryQuery(query_id=_query_id(row, tpl["category"], 0, len(queries) + 1), category=tpl["category"],
                          name=tpl.get("name") or tpl["category"], text=text, workers=list(tpl.get("workers") or []),
                          target_fields=fields, evidence_types=list(tpl.get("evidence_types") or []),
                          identifiers=list(s["identifier_list"]), source=source)
        queries.append(q)
        by_key[k] = q
        return True

    for tpl in qcfg.get("categories") or []:
        if not _applies(tpl.get("fields") or [], target_fields):
            na.append({"category": tpl["category"], "name": tpl.get("name"),
                       "reason": f"no requested field among {', '.join(tpl.get('fields') or [])}"})
            continue
        if not add(tpl, "template") and not any(q.category == tpl["category"] for q in queries):
            na.append({"category": tpl["category"], "name": tpl.get("name"),
                       "reason": "same question as an earlier category (merged)"})
    lo, hi = int(qset.get("min") or 5), int(qset.get("max") or 10)
    for tpl in qcfg.get("fallback_templates") or []:
        if len(queries) >= lo:
            break
        add(tpl, "fallback")
    queries = queries[:hi]
    body = {"row": [row.description, row.parent_context, row.item_label, row.unit_raw], "fields": target_fields,
            "queries": [(q.category, q.text, q.workers) for q in queries], "v": PLAN_VERSION}
    return RowQueryPlan(boq_item_id=row.boq_item_id, plan_key="boq:" + caches.stable_hash(body)[:56],
                        section=s["section_name"], target_fields=list(target_fields), queries=queries,
                        not_applicable=na, slots=dict(s),
                        versions={"plan": PLAN_VERSION, **bcfg.versions(row.discipline)})


def _row_view(row: BoqRow, target_fields: list[str]) -> str:
    return json.dumps({"serial": row.serial, "description": row.description, "label": row.item_label,
                       "unit": row.unit_raw, "parent_section": row.parent_section,
                       "parent_description": row.parent_description, "requested_fields": target_fields},
                      ensure_ascii=False)


def refine(plan: RowQueryPlan, row: BoqRow, client, acfg: dict) -> RowQueryPlan:
    """One structured model call: rewrites + at most max_model_queries additions, each validated."""
    qset = acfg.get("queries") or {}
    max_add = int(qset.get("max_model_queries") or 0)
    hi = int(qset.get("max") or 10)
    max_chars = int(qset.get("max_text_chars") or 240)
    variables = {"row": _row_view(row, plan.target_fields), "max_additions": max_add,
                 "queries": "\n".join(f"{q.category} ({q.name}): {q.text}" for q in plan.queries)}
    system, user, schema, version = prompts.get(prompts.QUERY_PLAN, variables)
    from eidos.copilot.boq_agent.runtime import json_call

    parsed, info = json_call(client, system, user, schema, name="boq_query_plan")
    if parsed is None:
        return plan.model_copy(update={"refined": {"applied": False, "prompt_version": version, **info}})
    spec = [t.upper() for t in plan.slots.get("spec_tokens") or []]
    item_words = {w.upper() for w in str(plan.slots.get("item") or "").split() if len(w) >= 3}
    label = str(plan.slots.get("label") or "").upper()

    def ok(text: str) -> str | None:
        t = _dedupe_words(" ".join(str(text or "").split()), max_chars)
        up = t.upper().replace("×", "X")
        if not t:
            return None
        if any(re.sub(r"\s+", "", s) not in re.sub(r"\s+", "", up) for s in spec):
            return None  # a rewrite must keep every size / rating token
        if item_words and not any(w in up or (len(w) > 4 and w.rstrip("S") in up) for w in item_words) \
                and not (label and label in up):
            return None  # names nothing of the row's item
        return t

    queries = [q.model_copy() for q in plan.queries]
    keys = {_words_key(q.text) for q in queries}
    rewritten, added, rejected = 0, 0, 0
    by_cat = {q.category: q for q in queries}
    for rw in parsed.get("rewrites") or []:
        q = by_cat.get(str(rw.get("category") or "").strip())
        t = ok(rw.get("text"))
        if q is None or t is None or _words_key(t) in keys:
            rejected += 1
            continue
        keys.discard(_words_key(q.text))
        q.text, q.source = t, "model"
        keys.add(_words_key(t))
        rewritten += 1
    for ad in (parsed.get("additions") or [])[:max_add]:
        cat = str(ad.get("category") or "").strip()
        base = by_cat.get(cat)
        t = ok(ad.get("text"))
        if base is None or t is None or _words_key(t) in keys or len(queries) >= hi:
            rejected += 1
            continue
        queries.append(base.model_copy(update={"query_id": _query_id(row, cat, 0, len(queries) + 1), "text": t,
                                               "source": "model"}))
        keys.add(_words_key(t))
        added += 1
    return plan.model_copy(update={"queries": queries, "refined": {
        "applied": bool(rewritten or added), "rewritten": rewritten, "added": added, "rejected": rejected,
        "prompt_version": version, **info}})


def plan_row(row: BoqRow, target_fields: list[str] | None = None, *, client=None, use_model: bool | None = None,
             qcfg: dict | None = None, acfg: dict | None = None) -> RowQueryPlan:
    """The row's retrieval plan (deterministic, refined by the model when configured and a client is given)."""
    qcfg = qcfg if qcfg is not None else bcfg.query_settings(row.discipline)[0]
    acfg = acfg if acfg is not None else bcfg.agent_settings()[0]
    targets = list(target_fields if target_fields is not None else row.target_fields)
    plan = deterministic_plan(row, targets, qcfg, acfg)
    want_model = (acfg.get("queries") or {}).get("refine_with_model", True) if use_model is None else use_model
    if want_model and client is not None and plan.queries:
        try:
            plan = refine(plan, row, client, acfg)
        except Exception as e:  # noqa: BLE001 - the deterministic plan stands
            log.warning("query plan refinement failed for row %s: %r", row.row, e)
            plan = plan.model_copy(update={"refined": {"applied": False, "error": repr(e)[:200]}})
    elif plan.refined is None:
        plan = plan.model_copy(update={"refined": {"applied": False, "reason": "model refinement off"
                                                   if not want_model else "no model configured"}})
    return plan


def targeted_queries(row: BoqRow, plan: RowQueryPlan, feedback: list[dict], executed: list[dict], round_no: int,
                     *, qcfg: dict, limit: int) -> list[CategoryQuery]:
    """New queries from evaluator feedback (recommended query / method per field); a query already asked (same
    words, same worker) is never repeated, so the loop ends when nothing new can be asked."""
    asked = {(_words_key(q.get("text") or ""), tuple(sorted(q.get("workers") or []))) for q in executed}
    out: list[CategoryQuery] = []
    s = plan.slots or {}
    workers_known = set((qcfg.get("workers") or {}).keys())
    for fb in sorted(feedback, key=lambda f: int(f.get("priority") or 2)):
        if fb.get("decision") != "retry_retrieval" or len(out) >= limit:
            continue
        text = str(fb.get("recommended_query") or "").strip()
        if not text:
            text = " ".join(x for x in (s.get("label"), s.get("item"), s.get("spec"),
                                        str(fb.get("missing_requirement") or "")) if x)
        text = _dedupe_words(text, 240)
        # the size / rating tokens always travel with a targeted query
        for tok in s.get("spec_tokens") or []:
            if re.sub(r"\s+", "", tok.upper()) not in re.sub(r"\s+", "", text.upper()):
                text = f"{text} {tok}"
        method = fb.get("recommended_method")
        workers = [method] if method in workers_known else ["semantic"]
        key = (_words_key(text), tuple(sorted(workers)))
        if not text or key in asked:
            continue
        asked.add(key)
        cat = {"qty": "Q3", "scope_of_supply": "Q4", "remarks": "Q10", "unit_rate": "Q8",
               "unit_rate_words": "Q8", "total_amount": "Q8", "contingency": "Q9"}.get(fb.get("field"), "Q1")
        out.append(CategoryQuery(query_id=_query_id(row, cat, round_no, len(out) + 1), category=cat,
                                 name=f"targeted_{fb.get('failure_type')}", text=text, workers=workers,
                                 target_fields=[fb.get("field")] if fb.get("field") else list(plan.target_fields),
                                 identifiers=list(s.get("identifier_list") or []), round=round_no, source="feedback",
                                 feedback_id=fb.get("feedback_id")))
    return out


__all__ = ["PLAN_VERSION", "deterministic_plan", "plan_row", "refine", "section_profile", "slots",
           "targeted_queries"]
