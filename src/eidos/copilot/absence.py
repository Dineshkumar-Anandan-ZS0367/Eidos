"""Evidence-availability probe: is there a quantity source for a cell anywhere in the pack? (deterministic, no model)

    probe = probe_requirement(req, version_ids)    # {"state": candidate_source | no_candidate, "pages", "terms", ...}
    summary = probe_workbook(workbook_id, version_ids, write=True)   # every eligible cell; stored on the requirement

This is the provisional ANSWERABLE denominator: a cell is `candidate_source` when
1. a route already produced a value for it with cited evidence (census, take-off, extraction), or
2. a table row prints the item's key words together with a quantity field (QTY / NOS / QUANTITY ...), or
3. a text object prints the item's key words together with a number in a unit of the row's kind
   (count, length, area, volume, mass);
and, for location-matrix columns, the source page also names the location. Otherwise `no_candidate`, with the search
terms and the zero hits stored as proof. A candidate is not an answer (the quantity may still be a rule, a per-item
figure or another scope): it only says a source exists to be examined. Absence here is "nothing of the kind is
printed in the pack's text layer"; drawn-only quantities (symbols on plans) are covered by route 1 only.

Nothing names a client, a document or an item: stop words, quantity headers and unit patterns are configuration
(ruleset `copilot_evidence_probe`).
"""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

RULESET_KEY = "copilot_evidence_probe"
VERSION = 1

DEFAULTS: dict = {
    "max_terms": 3,          # the most distinctive words of the item name (longest first)
    "min_term_chars": 3,
    "stop_words": ["THE", "AND", "FOR", "WITH", "OF", "IN", "ON", "TO", "OR", "AS", "BY", "ALL", "ANY", "EACH",
                   "PROVIDING", "PROVIDE", "SUPPLY", "SUPPLYING", "FIXING", "LAYING", "INSTALLATION", "INSTALLING",
                   "ERECTION", "TYPE", "MAKE", "APPROVED", "EQUIVALENT", "INCLUDING", "COMPLETE", "WORK", "WORKS",
                   "ITEM", "ITEMS", "OTHER", "SIZE", "SIZES", "NOS", "DRAWING", "DRAWINGS", "DETAIL", "DETAILS",
                   "SPECIFICATION", "SPECIFICATIONS", "REQUIRED", "ETC", "MM", "THK", "THICK", "AS PER", "SAME"],
    "quantity_field_pattern": r"\b(QTY|QUANTITY|QUANTITIES|NOS?\.?|NUMBER|NO\.?\s*OF|TOTAL)\b",
    "unit_patterns": {
        "count": r"\d+(?:\.\d+)?\s*(?:NOS?\b\.?|NUMBERS\b|SETS?\b|PCS\b|EA\b)",
        "length": r"\d+(?:\.\d+)?\s*(?:M\b|MTRS?\b|METRES?\b|METERS?\b|RMT?\b|LM\b|KM\b)",
        "area": r"\d+(?:\.\d+)?\s*(?:SQ\.?\s*M\b|M2\b|M²|SQM\b)",
        "volume": r"\d+(?:\.\d+)?\s*(?:CU\.?\s*M\b|M3\b|M³|CUM\b)",
        "mass": r"\d+(?:\.\d+)?\s*(?:KGS?\b|MT\b|TONNES?\b|TONS?\b)",
    },
    "max_pages": 8,
}


def settings() -> dict:
    try:
        from eidos.copilot import caches

        cfg, _rules, _ver = caches.ruleset_config(RULESET_KEY, DEFAULTS)
        return cfg
    except Exception as e:  # noqa: BLE001 - no DB ruleset: code defaults
        log.debug("evidence probe settings fallback: %s", e)
        return dict(DEFAULTS)


def item_terms(description: str, cfg: dict) -> list[str]:
    """The most distinctive words of the row's item name (its head, before "of <make>" / a comma / a bracket)."""
    head = re.split(r"\s+OF\s+'|[,;:(]", str(description or ""), maxsplit=1)[0]
    stop = {str(w).upper() for w in cfg.get("stop_words") or []}
    words = [w for w in re.findall(r"[A-Z][A-Z\-]+", head.upper())
             if len(w) >= int(cfg.get("min_term_chars") or 3) and w not in stop]
    seen = list(dict.fromkeys(words))
    return sorted(seen, key=len, reverse=True)[: int(cfg.get("max_terms") or 3)]


def spec_patterns(description: str, cfg: dict) -> list[tuple[str, str]]:
    """(token, loose regex) for the size / rating tokens of the description (opt-in keep_spec_tokens with
    spec_token_patterns; default none, so other workflows keep probing item words only)."""
    if not cfg.get("keep_spec_tokens"):
        return []
    from eidos.copilot.planner import spec_regex, spec_tokens

    toks = spec_tokens(description, cfg.get("spec_token_patterns"))[: int(cfg.get("max_spec_tokens") or 3)]
    return [(t, spec_regex(t)) for t in toks if spec_regex(t)]


def _kind(unit: str | None) -> str | None:
    from eidos.copilot.planner import planner_settings, unit_dimension

    try:
        _u, dim = unit_dimension(unit, planner_settings()[0])
    except Exception:  # noqa: BLE001
        return None
    return {"weight": "mass"}.get(dim, dim)


def _tsquery(words: list[str]) -> str:
    return " & ".join(re.sub(r"[^a-z0-9]", "", w.lower()) for w in words if re.sub(r"[^a-z0-9]", "", w.lower()))


def _location_words(req: Any) -> list[str]:
    dim = getattr(req, "dimension", None) or {}
    if str(dim.get("kind") or "") not in ("location", "area"):
        return []
    return [w for w in re.findall(r"[A-Z][A-Z0-9]+", str(dim.get("label") or "").upper()) if len(w) >= 3][:3]


def _route_value(req_id: str) -> list[int] | None:
    """Pages of a current valued answer's cited support / calculation evidence (route-proven source)."""
    from eidos.ui_data.read import _rows

    rows = _rows("""SELECT DISTINCT e.page_number FROM copilot_answers a
                    JOIN copilot_answer_evidence e ON e.answer_id = a.id
                    WHERE a.requirement_id = :r AND NOT a.superseded AND a.value IS NOT NULL
                      AND a.value::text <> 'null' AND e.role IN ('support', 'calc_input')""", r=str(req_id))
    return [int(r["page_number"]) for r in rows if r.get("page_number") is not None] if rows else None


def probe_requirement(req: Any, version_ids: list[str], cfg: dict | None = None, *, cache: dict | None = None) -> dict:
    from eidos.ui_data.read import _rows

    cfg = cfg or settings()
    terms = item_terms(getattr(req, "description_raw", "") or "", cfg)
    if not terms and cfg.get("parent_terms_when_empty"):  # "3.1 1C X 630 sq.mm" names its item in the parent
        for p in reversed(list(getattr(req, "parent_context", None) or [])):
            terms = item_terms(str(p or ""), cfg)
            if terms:
                break
    specs = spec_patterns(getattr(req, "description_raw", "") or "", cfg)
    loc = _location_words(req)
    kind = _kind(getattr(req, "unit_raw", None) or getattr(req, "unit_normalized", None))
    out = {"version": VERSION, "terms": terms, "location": loc, "kind": kind, "state": "no_candidate", "pages": [],
           "via": None}
    if specs:
        out["spec_tokens"] = [t for t, _rx in specs]
    routed = _route_value(str(getattr(req, "id", "")))
    if routed is not None:
        out.update(state="candidate_source", pages=routed[: int(cfg.get("max_pages") or 8)], via="route_value")
        return out
    if not terms and not specs:
        out["reason"] = "no item words to search"
        return out
    key = (tuple(terms), tuple(t for t, _ in specs), tuple(loc), kind, tuple(version_ids))
    if cache is not None and key in cache:
        return {**out, **cache[key]}
    tsq = _tsquery(terms)
    spec_params = {f"sp{i}": rx for i, (_t, rx) in enumerate(specs)}
    loc_tsq = _tsquery(loc) if loc else None
    unit_rx = (cfg.get("unit_patterns") or {}).get(kind or "", None)
    pages: list[int] = []
    via = None
    for v in version_ids:
        # 1. table rows: key words + a quantity field (header or value cell), location named on the page
        sql = """SELECT DISTINCT p.page_number FROM table_rows r JOIN extracted_tables t ON t.id = r.table_id
                 JOIN pages p ON p.id = t.page_id
                 WHERE p.document_version_id = :v""" + (
                    " AND to_tsvector('simple', r.row_data::text) @@ to_tsquery('simple', :q)" if tsq else "") + """
                   AND r.row_data::text ~* :qf""" + "".join(f" AND r.row_data::text ~* :{k}" for k in spec_params)
        params = {"v": str(v), "q": tsq, "qf": cfg.get("quantity_field_pattern") or DEFAULTS["quantity_field_pattern"],
                  **spec_params}
        if loc_tsq:
            sql += " AND to_tsvector('simple', coalesce(p.full_text, '')) @@ to_tsquery('simple', :lq)"
            params["lq"] = loc_tsq
        rows = _rows(sql + " LIMIT 20", **params)
        if rows:
            pages += [int(r["page_number"]) for r in rows]
            via = "table_quantity"
            continue
        # 2. text objects: key words + a number in the row's unit kind
        if unit_rx:
            sql = """SELECT DISTINCT p.page_number FROM information_objects o JOIN pages p ON p.id = o.page_id
                     WHERE o.document_version_id = :v""" + (
                " AND to_tsvector('simple', coalesce(o.title, '') || ' ' || coalesce(o.content_text, ''))"
                " @@ to_tsquery('simple', :q)" if tsq else "") + """
                       AND upper(o.content_text) ~ :u""" + "".join(
                f" AND o.content_text ~* :{k}" for k in spec_params)
            params = {"v": str(v), "q": tsq, "u": unit_rx, **spec_params}
            if loc_tsq:
                sql += " AND to_tsvector('simple', coalesce(p.full_text, '')) @@ to_tsquery('simple', :lq)"
                params["lq"] = loc_tsq
            rows = _rows(sql + " LIMIT 20", **params)
            if rows:
                pages += [int(r["page_number"]) for r in rows]
                via = "text_quantity"
    res = {"state": "candidate_source" if pages else "no_candidate",
           "pages": sorted(set(pages))[: int(cfg.get("max_pages") or 8)], "via": via}
    if not pages:
        res["reason"] = (f"no table row or text object prints {' + '.join(terms + [t for t, _ in specs])} with a "
                         f"{kind or 'quantity'} quantity" + (f" on a page naming {' '.join(loc)}" if loc else ""))
    if cache is not None:
        cache[key] = res
    return {**out, **res}


def probe_workbook(workbook_id: str, version_ids: list[str], *, write: bool = True, progress=None) -> dict:
    """Probe every eligible cell (run work: extract / calculate / validate_existing) of a workbook; store the result
    on the requirement (`attributes._evidence_probe`) when `write`. Returns counts per state."""
    import uuid
    from collections import Counter

    from sqlalchemy import select

    from eidos.copilot import answers, applicability
    from eidos.db.models import EngineeringRequirement
    from eidos.db.session import session_scope

    cfg = settings()
    with session_scope() as s:
        reqs = [answers.requirement_model(r) for r in s.scalars(
            select(EngineeringRequirement).where(EngineeringRequirement.workbook_id == uuid.UUID(str(workbook_id))))]
    eligible = [r for r in reqs if (applicability.run_action(r) or "extract") in applicability.WORK_ACTIONS
                and r.status not in ("skipped_existing", "not_applicable")]
    cache: dict = {}
    counts: Counter = Counter()
    results: dict[str, dict] = {}
    for i, r in enumerate(eligible):
        res = probe_requirement(r, version_ids, cfg, cache=cache)
        results[str(r.id)] = res
        counts[res["state"]] += 1
        if res.get("via"):
            counts[f"via:{res['via']}"] += 1
        if progress and i % 200 == 0:
            progress(i, len(eligible))
    if write:
        with session_scope() as s:
            for rid, res in results.items():
                row = s.get(EngineeringRequirement, uuid.UUID(rid))
                if row is not None:
                    row.attributes = {**(row.attributes or {}), "_evidence_probe": res}
    return {"workbook_id": str(workbook_id), "total": len(reqs), "eligible": len(eligible), **dict(counts)}


__all__ = ["DEFAULTS", "RULESET_KEY", "item_terms", "probe_requirement", "probe_workbook", "settings",
           "spec_patterns"]
