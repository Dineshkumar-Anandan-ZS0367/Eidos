"""Copilot learning (agent memory, package B of docs/MEMORY_CONTRACTS.md).

The Copilot learns ONLY from human decisions, and what it learns is a short note on HOW to find or read things -
never a value. Writing (each hook runs after the decision committed and never fails or rolls it back; a refused
note is logged):

    on_schema_approved(workbook_id, actor=..., s=None)     HITL #1: one note per sheet on the template scope
                                                           (+ alias notes for dimension labels the engineer edited)
    on_alias_decision(workbook_id, label, ...)              HITL #1 alias confirm / edit: a template-scope note
    on_answer_reviewed(answer_id, action, actor, comment)   HITL #2 correct / viewer edit / reject: a reason-coded
                                                           note on the template scope and the evidence packs

Reading (only when memory.enabled and memory.copilot.plan_hints):

    context_for(req, version_ids=None) -> MemoryContext(enabled, version, text, scopes)

renders the template (workbook header signature) + pack (evidence documents) + global memory once per
memory_version (memoized briefly, so one run batch reads the memory table once, not per model call). The planner
puts `version` into the plan-cache key (and so, through the plan, into the retrieval / answer keys) and `text`
into the planner, adjudication and investigation prompts, marked "not evidence". Memory off -> OFF: no memory
table read, no key part, an empty prompt variable (prompts and keys byte-identical to the memory-less code).

Templates, topics, scopes, limits and the deterministic correction-reason rules come from ruleset
`copilot_memory_learning` (config/seed/copilot/memory.yaml); DEFAULT_RULES below is identical. Values never reach
memory: requirement text and comments are scrubbed (quantities, bare numbers in comments, the AI and corrected
values -> `value_placeholder`), and eidos.memory.service refuses number + unit patterns on top."""

from __future__ import annotations

import logging
import math
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any

from eidos.copilot import caches
from eidos.memory import service as memsvc

log = logging.getLogger("eidos.copilot.learning")

RULESET_KEY = "copilot_memory_learning"
MEMO_TTL_S = caches.SNAPSHOT_TTL_S  # one run batch reads the memory table once per window, not per model call

# Identical to config/seed/copilot/memory.yaml (ruleset copilot_memory_learning): a DB without the ruleset behaves
# the same (tests/memory_copilot checks it).
DEFAULT_RULES: list[dict] = [
    {"id": "settings", "priority": 0, "then": {
        "kind": "settings",
        "value_placeholder": "[value]",
        "max_list_items": 12,
        "text_chars": 120,
        "comment_chars": 200,
        "reading": {
            "kinds": ["template", "pack", "global"],
            "max_chars": 6000,
            "header": ("Memory from earlier engineer reviews - how to find and read things in these workbooks and "
                       "documents. It is NOT evidence: never cite it and never take a value from it; every value "
                       "must come from the evidence."),
        },
        "schema": {
            "topic": "sheet_{slug}",
            "source_kind": "hitl_schema",
            "skip_table_types": ["ignore"],
            "supersede": True,
            "table_type_labels": {"location_matrix": "location matrix", "hierarchical": "hierarchical",
                                  "multi_area": "multi-area", "attribute_rich": "attribute-rich",
                                  "weight_breakup": "weight breakup", "comparison": "comparison", "notes": "notes",
                                  "ignore": "ignored", "other": "other"},
            "column_groups": [
                {"label": "description", "roles": ["description"]},
                {"label": "item number", "roles": ["serial"]},
                {"label": "unit", "roles": ["unit"]},
                {"label": "location", "dimension_kinds": ["location"]},
                {"label": "area", "dimension_kinds": ["area"]},
                {"label": "tank", "dimension_kinds": ["tank"]},
                {"label": "revision", "dimension_kinds": ["revision"], "roles": ["revision_quantity"]},
                {"label": "quantity", "roles": ["quantity"]},
                {"label": "attribute", "roles": ["attribute"]},
                {"label": "remarks (constraints)", "roles": ["remarks"]},
                {"label": "total (formula, never filled)", "roles": ["total"]},
            ],
        },
        "alias": {"topic": "aliases", "source_kind": "hitl_alias", "dimension_kinds": ["location", "area", "tank"]},
        "correction": {
            "topic": "correction_{reason}",
            "source_kind": "hitl_correction",
            "actions": ["correct", "reject"],
            "scopes": ["template", "pack"],
            "evidence_roles": ["support", "calc_input", "conflict"],
            "max_evidence": 3,
            "default_reason": "other",
        },
        "templates": {
            "schema_sheet": ("Sheet '{sheet}' is a {table_type} table: header rows {header_rows}, data from row "
                             "{data_start_row}{data_end}. Columns - {columns}.{hierarchy} Fill targets: {targets}."),
            "schema_data_end": " to row {data_end_row}",
            "schema_group": "{label}: {items}",
            "schema_column": "{column} ({name})",
            "schema_hierarchy": " Item hierarchy by {mode}.",
            "schema_no_targets": "none (read only)",
            "alias_edit": ("Location header '{header}' (sheet '{sheet}', column {column}) is called '{label}' in the "
                           "drawings."),
            "alias_confirm": "Location '{label}' is also called {aliases} in the drawings.",
            "correction": "{family}: {reason_text}{evidence_part}{comment_part}",
            "correction_family": "Sheet '{sheet}', item '{description}' [{unit}]{label_part}",
            "correction_label": " at {kind} '{label}'",
            "correction_evidence": " Evidence that misled: {evidence}.",
            "correction_comment": " Engineer's comment: \"{comment}\"",
            "evidence_item": "{doc} p.{page}",
            "reasons": {
                "double_count": ("an earlier answer counted the same item twice (several views, sheets or tables "
                                 "show the same object); de-duplicate by tag / drawing before adding."),
                "unit_scale": ("an earlier answer was off by a unit scale factor; check the unit of the source "
                               "column or table (for example kg vs MT, mm vs m) and convert before answering."),
                "wrong_location": ("an earlier answer took evidence from another location / area; confirm that the "
                                   "drawing or table belongs to this location before using it."),
                "wrong_revision": ("an earlier answer used a superseded revision; use the latest revision of the "
                                   "drawing or schedule."),
                "missing_evidence": ("an earlier search found no value although the engineer found one; search "
                                     "further schedules, BOMs and drawings before answering not found."),
                "other": "an earlier answer was corrected by the engineer; re-check the evidence carefully.",
            },
        },
    }},
    {"id": "reason_missing_evidence", "priority": 10,
     "then": {"kind": "reason", "reason": "missing_evidence", "test": "no_ai_value"}},
    {"id": "reason_double_count", "priority": 20,
     "then": {"kind": "reason", "reason": "double_count", "test": "ratio", "ratios": [2.0, 0.5], "tolerance": 0.02}},
    {"id": "reason_unit_scale", "priority": 30,
     "then": {"kind": "reason", "reason": "unit_scale", "test": "power_of_ten", "min_exponent": 1, "max_exponent": 6,
              "tolerance": 0.02, "unit_changed": True}},
    {"id": "reason_wrong_location", "priority": 40,
     "then": {"kind": "reason", "reason": "wrong_location", "test": "keywords",
              "keywords": ["location", "wrong area", "other area", "another area", "different area",
                           "wrong building", "other building", "wrong place", "elsewhere", "belongs to"]}},
    {"id": "reason_wrong_revision", "priority": 50,
     "then": {"kind": "reason", "reason": "wrong_revision", "test": "keywords",
              "keywords": ["revision", "rev", "superseded", "outdated", "old drawing", "older drawing",
                           "latest drawing", "previous issue"]}},
    {"id": "reason_double_count_comment", "priority": 60,
     "then": {"kind": "reason", "reason": "double_count", "test": "keywords",
              "keywords": ["double", "doubled", "twice", "duplicate", "duplicated", "counted again",
                           "double counted"]}},
    {"id": "reason_unit_scale_comment", "priority": 70,
     "then": {"kind": "reason", "reason": "unit_scale", "test": "keywords",
              "keywords": ["wrong unit", "unit conversion", "scale"]}},
]
DEFAULTS: dict = {k: v for k, v in DEFAULT_RULES[0]["then"].items() if k != "kind"}


# ---------------------------------------------------------------------------------------------- settings
def learning_config(s=None) -> tuple[dict, list[dict]]:
    """(settings = DEFAULTS < ruleset settings blocks, reason rules in priority order [then blocks + id])."""
    cfg, rules, _v = caches.ruleset_config(RULESET_KEY, DEFAULTS, s, kind="settings")
    if not rules:
        rules = DEFAULT_RULES
    reasons = [{**(r.get("then") or {}), "id": r.get("id")}
               for r in sorted(rules, key=lambda r: r.get("priority", 100))
               if (r.get("then") or {}).get("kind") == "reason"]
    return cfg, reasons


def memory_settings(s=None) -> dict:
    """The profile `memory` block over eidos.memory.service.DEFAULTS (DEFAULTS when there is no database)."""
    try:
        if s is not None:
            return memsvc.settings(s)
        from eidos.db.session import session_scope

        with session_scope() as sess:
            return memsvc.settings(sess)
    except Exception as e:  # noqa: BLE001 - no database: code defaults (memory off)
        log.debug("memory settings unavailable: %s", e)
        return memsvc.settings(None)


def switch_on(mcfg: dict, switch: str) -> bool:
    """memory.enabled AND memory.copilot.<switch>."""
    return bool(mcfg.get("enabled")) and bool((mcfg.get("copilot") or {}).get(switch, True))


# ---------------------------------------------------------------------------------------------- scrubbing
_NUM_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?")
_ID_CHARS = r"\w\-/:."  # characters that make a number part of an identifier (020-T-1001, 1:4:8, R-1)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(float(v)) else None
    t = str(v).strip().replace(",", "")
    try:
        f = float(t)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _strip_value(text: str, value: Any, ph: str) -> str:
    """Every standalone occurrence of a value (any number formatting: 2468, 2,468.0 ...) -> placeholder."""
    if value in (None, ""):
        return text
    num = _num(value)
    if num is None:
        v = str(value).strip()
        if len(v) < 2:
            return text
        return re.sub(rf"(?<![\w]){re.escape(v)}(?![\w])", ph, text, flags=re.IGNORECASE)

    def rep(m: re.Match) -> str:
        tok = m.group(0)
        core = tok.rstrip(",")
        a, b = m.start(), m.start() + len(core)
        before = text[a - 1] if a > 0 else " "
        after = text[b] if b < len(text) else " "
        if re.match(rf"[{_ID_CHARS}]", before) or re.match(r"[\-/:]", after):
            return tok  # part of an identifier / another number (020-T-1001, p.3, 1:4:8); "4500ft" is the value
        n = _num(core)
        if n is not None and abs(n - num) <= 1e-9 * max(1.0, abs(num)):
            return ph + tok[len(core):]
        return tok

    return _NUM_TOKEN.sub(rep, text)


def scrub(text: Any, mcfg: dict, lcfg: dict, *, values=(), strip_numbers: bool = False,
          limit: int | None = None) -> str:
    """Text safe for a memory note: quantities (memory.reject_value_patterns) and the given values -> placeholder;
    with strip_numbers (engineer comments) every number that is not part of an identifier too."""
    ph = str(lcfg.get("value_placeholder") or "[value]")
    t = " ".join(str(text or "").split())
    for v in values:
        t = _strip_value(t, v, ph)
    for pat in mcfg.get("reject_value_patterns") or []:
        try:
            t = re.sub(pat, ph, t)
        except re.error as e:
            log.debug("bad reject_value_pattern %r: %s", pat, e)
    t = re.sub(rf"\d[\d,.]*[,.]{re.escape(ph)}", ph, t)  # the thousands part of a scrubbed quantity
    if strip_numbers:  # comments: a letterless number token, or a number glued to a short unit ("4500ft")
        t = " ".join(re.sub(r"\d(?:[\d.,:/*+\-–]*\d)?", ph, w) if re.search(r"\d", w)
                     and not re.search(r"[A-Za-z]", w)
                     else re.sub(r"^([(\[]?)\d[\d.,]*(?=[A-Za-z]{1,6}[).,;:!?]*$)", rf"\g<1>{ph}", w)
                     for w in t.split())
    t = re.sub(rf"(?:{re.escape(ph)}[\s,;]*){{2,}}", ph + " ", t).strip()
    if limit and len(t) > limit:
        t = t[: max(1, limit - 1)].rstrip() + "…"
    return t


def _fmt(template: str, **vals) -> str:
    class _Safe(dict):
        def __missing__(self, k):
            return ""

    try:
        return str(template or "").format_map(_Safe(vals))
    except (ValueError, IndexError) as e:
        log.debug("bad memory template %r: %s", template, e)
        return ""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")[:48] or "sheet"


def _norm_label(x: Any) -> str:
    return re.sub(r"\s+", " ", str(x or "").strip()).upper()


def _cap_list(items: list[str], n: int) -> str:
    items = [i for i in items if i]
    more = len(items) - n
    return ", ".join(items[:n]) + (f", +{more} more" if more > 0 else "")


def _final(content: str, mcfg: dict, lcfg: dict, values=()) -> str:
    """Last pass over a whole note: quantities and the values out, within max_entry_chars."""
    limit = int(mcfg.get("max_entry_chars") or memsvc.DEFAULTS["max_entry_chars"])
    return scrub(content, mcfg, lcfg, values=values, limit=limit)


# ---------------------------------------------------------------------------------------------- DB helpers
def header_signature(s, workbook_id) -> str | None:
    """The workbook's template key: its approved schema's header signature, else its latest profile's."""
    from sqlalchemy import select

    from eidos.db.models import WorkbookProfile

    if not workbook_id:
        return None
    try:
        wid = workbook_id if isinstance(workbook_id, uuid.UUID) else uuid.UUID(str(workbook_id))
    except (TypeError, ValueError):
        return None
    q = select(WorkbookProfile.header_signature).where(WorkbookProfile.workbook_id == wid,
                                                       WorkbookProfile.header_signature.is_not(None))
    sig = s.scalar(q.where(WorkbookProfile.kind == "approved", WorkbookProfile.status == "approved")
                   .order_by(WorkbookProfile.version.desc(), WorkbookProfile.created_at.desc()).limit(1))
    return sig or s.scalar(q.order_by(WorkbookProfile.created_at.desc()).limit(1))


def _valid_uuids(values) -> list[str]:
    out = []
    for v in values or []:
        try:
            out.append(str(uuid.UUID(str(v))))
        except (TypeError, ValueError):
            continue
    return out


def _workbook_versions(s, workbook_id) -> list[str]:
    from eidos.db.models import Workbook

    try:
        wb = s.get(Workbook, uuid.UUID(str(workbook_id))) if workbook_id else None
    except (TypeError, ValueError):
        return []
    return _valid_uuids(wb.evidence_version_ids if wb is not None else [])


def _run(fn, s=None, what: str = "learning"):
    """Run a learning step in its own transaction (or a savepoint of the caller's session); never raises."""
    try:
        if s is not None:
            with s.begin_nested():
                out = fn(s)
        else:
            from eidos.db.session import session_scope

            with session_scope() as sess:
                out = fn(sess)
        clear_memo()
        return out
    except Exception as e:  # noqa: BLE001 - memory must never fail or roll back the human decision
        log.warning("copilot memory %s skipped: %s", what, e)
        return []


def _remember(s, scope, content: str, *, topic: str, source: dict, actor: str, mcfg: dict) -> dict | None:
    try:
        return memsvc.remember(s, scope, content, topic=topic, source=source, actor=actor or "engineer", cfg=mcfg)
    except memsvc.MemoryInputError as e:
        log.info("copilot memory note refused (%s/%s): %s", scope.kind, topic, e)
        return None


def _supersede(s, scope, topic: str, keep_id: str, source_kind: str, actor: str, mcfg: dict) -> int:
    """Disable earlier active notes of the same scope + topic written by the same decision type."""
    from sqlalchemy import select

    from eidos.db.models import AgentMemoryEntry

    n = 0
    rows = s.scalars(select(AgentMemoryEntry).where(
        AgentMemoryEntry.scope_kind == scope.kind, AgentMemoryEntry.scope_key == scope.key,
        AgentMemoryEntry.topic == topic, AgentMemoryEntry.status == "active")).all()
    for e in rows:
        if str(e.id) != keep_id and (e.source or {}).get("kind") == source_kind:
            memsvc.review(s, e.id, "disable", actor=actor, comment="superseded by a newer approved schema", cfg=mcfg)
            n += 1
    return n


# ---------------------------------------------------------------------------------------------- schema notes
def _column_name(c: dict) -> str:
    return str(c.get("dimension_label") or c.get("header") or c.get("attribute") or "").strip()


def sheet_note(sheet: dict, lcfg: dict, mcfg: dict) -> str:
    """One approved sheet mapping -> note text (from the ruleset templates)."""
    tpl = lcfg.get("templates") or {}
    sc = lcfg.get("schema") or {}
    n = int(lcfg.get("max_list_items") or 12)
    chars = int(lcfg.get("text_chars") or 120)
    cols = [c if isinstance(c, dict) else c.model_dump() for c in sheet.get("columns") or []]
    used: set[str] = set()
    groups: list[str] = []
    unit_source = sheet.get("unit_source")
    for g in sc.get("column_groups") or []:
        roles, kinds = set(g.get("roles") or []), set(g.get("dimension_kinds") or [])
        items = []
        for c in cols:
            if c.get("column") in used or c.get("role") == "ignore":
                continue
            if c.get("role") in roles or (c.get("dimension_kind") and c.get("dimension_kind") in kinds):
                used.add(c.get("column"))
                name = scrub(_column_name(c), mcfg, lcfg, limit=chars)
                items.append(_fmt(tpl.get("schema_column"), column=c.get("column"), name=name) if name
                             else str(c.get("column")))
        if not items and "unit" in roles and unit_source and unit_source not in used:
            items.append(str(unit_source))
        if items:
            groups.append(_fmt(tpl.get("schema_group"), label=g.get("label"), items=_cap_list(items, n)))
    targets = [str(c.get("column")) for c in cols if c.get("target")]
    rows = sorted(int(r) for r in sheet.get("header_rows") or [] if str(r).lstrip("-").isdigit())
    header_rows = (f"{rows[0]}-{rows[-1]}" if len(rows) > 1 and rows[-1] - rows[0] == len(rows) - 1
                   else ", ".join(map(str, rows))) or "-"
    mode = (sheet.get("hierarchy") or {}).get("mode")
    tt = str(sheet.get("table_type") or "other")
    return _fmt(tpl.get("schema_sheet"),
                sheet=scrub(sheet.get("sheet_name"), mcfg, lcfg, limit=chars),
                table_type=(sc.get("table_type_labels") or {}).get(tt, tt.replace("_", " ")),
                header_rows=header_rows, data_start_row=sheet.get("data_start_row"),
                data_end=(_fmt(tpl.get("schema_data_end"), data_end_row=sheet.get("data_end_row"))
                          if sheet.get("data_end_row") else ""),
                columns="; ".join(groups) or "-",
                hierarchy=_fmt(tpl.get("schema_hierarchy"), mode=str(mode).replace("_", " ")) if mode else "",
                targets=_cap_list(targets, n) if targets else (tpl.get("schema_no_targets") or "-"))


def _baseline_labels(s, workbook_id) -> dict[tuple[str, str], str]:
    """(sheet, column) -> dimension_label of the newest proposal the engineer did not edit (AI / template /
    deterministic); an approved label that differs is an alias the engineer edited."""
    from sqlalchemy import select

    from eidos.db.models import WorkbookProfile

    rows = s.scalars(select(WorkbookProfile).where(WorkbookProfile.workbook_id == workbook_id,
                                                   WorkbookProfile.kind == "proposal")
                     .order_by(WorkbookProfile.version.desc(), WorkbookProfile.created_at.desc())).all()
    for r in rows:
        body = r.body or {}
        if (body.get("meta") or {}).get("source") == "edited":
            continue
        return {(sh.get("sheet_name"), c.get("column")): c.get("dimension_label")
                for sh in body.get("sheets") or [] for c in sh.get("columns") or [] if c.get("dimension_label")}
    return {}


def on_schema_approved(workbook_id, *, actor: str = "engineer", s=None) -> list[dict]:
    """HITL #1 approved: one template-scope note per sheet (topic sheet_<slug>) from the approved mapping, plus an
    alias note for every location / area label the engineer edited. Never raises."""
    def do(sess) -> list[dict]:
        mcfg = memory_settings(sess)
        if not switch_on(mcfg, "learn_from_schema") and not switch_on(mcfg, "learn_from_aliases"):
            return []
        from eidos.copilot.workbook.schema_agent import latest_row

        wid = uuid.UUID(str(workbook_id))
        row = latest_row(sess, wid, "approved", "approved")
        if row is None or not row.header_signature:
            return []
        lcfg, _ = learning_config(sess)
        scope = memsvc.Scope("template", row.header_signature)
        body = row.body or {}
        out: list[dict] = []
        sc = lcfg.get("schema") or {}
        if switch_on(mcfg, "learn_from_schema"):
            skip = set(sc.get("skip_table_types") or [])
            for sh in body.get("sheets") or []:
                if sh.get("table_type") in skip:
                    continue
                topic = _fmt(sc.get("topic") or "sheet_{slug}", slug=_slug(sh.get("sheet_name")))
                content = _final(sheet_note(sh, lcfg, mcfg), mcfg, lcfg)
                src = {"kind": sc.get("source_kind") or "hitl_schema",
                       "refs": {"workbook_id": str(wid), "profile_id": str(row.id), "sheet": sh.get("sheet_name")}}
                e = _remember(sess, scope, content, topic=topic, source=src, actor=actor, mcfg=mcfg)
                if e is not None:
                    out.append(e)
                    if sc.get("supersede", True) and e.get("status") == "active":
                        _supersede(sess, scope, e["topic"], e["id"], src["kind"], actor, mcfg)
        if switch_on(mcfg, "learn_from_aliases"):
            al = lcfg.get("alias") or {}
            kinds = set(al.get("dimension_kinds") or [])
            base = _baseline_labels(sess, wid)
            for sh in body.get("sheets") or []:
                for c in sh.get("columns") or []:
                    label, kind = c.get("dimension_label"), c.get("dimension_kind")
                    before = base.get((sh.get("sheet_name"), c.get("column")))
                    if not label or kind not in kinds or not before or _norm_label(before) == _norm_label(label):
                        continue
                    e = _alias_note(sess, scope, lcfg, mcfg, actor, workbook_id=wid, action="edit",
                                    sheet=sh.get("sheet_name"), column=c.get("column"),
                                    header=c.get("header") or before, label=label)
                    if e is not None:
                        out.append(e)
        return out

    return _run(do, s, "schema approval")


# ---------------------------------------------------------------------------------------------- alias notes
def _alias_note(sess, scope, lcfg: dict, mcfg: dict, actor: str, *, workbook_id, action: str, label: str,
                aliases=(), sheet=None, column=None, header=None) -> dict | None:
    tpl = lcfg.get("templates") or {}
    al = lcfg.get("alias") or {}
    chars = int(lcfg.get("text_chars") or 120)

    def clean(x):
        return scrub(x, mcfg, lcfg, limit=chars)

    if action == "edit" and header:
        content = _fmt(tpl.get("alias_edit"), header=clean(header), sheet=clean(sheet or "-"),
                       column=clean(column or "-"), label=clean(label))
    else:
        names = [f"'{clean(a)}'" for a in aliases or [] if str(a or "").strip()
                 and _norm_label(a) != _norm_label(label)]
        if not names:
            return None
        content = _fmt(tpl.get("alias_confirm"), label=clean(label),
                       aliases=_cap_list(names, int(lcfg.get("max_list_items") or 12)))
    src = {"kind": al.get("source_kind") or "hitl_alias",
           "refs": {"workbook_id": str(workbook_id), "action": action, "sheet": sheet, "column": column}}
    return _remember(sess, scope, _final(content, mcfg, lcfg), topic=al.get("topic") or "aliases", source=src,
                     actor=actor, mcfg=mcfg)


def on_alias_decision(workbook_id, label: str, *, aliases=(), action: str = "confirm", sheet: str | None = None,
                      column: str | None = None, header: str | None = None, actor: str = "engineer",
                      s=None) -> list[dict]:
    """HITL #1 alias confirmed (label + its other names) or edited (workbook header -> drawing name): one
    template-scope note. Never raises."""
    def do(sess) -> list[dict]:
        mcfg = memory_settings(sess)
        if not switch_on(mcfg, "learn_from_aliases"):
            return []
        sig = header_signature(sess, workbook_id)
        if not sig:
            return []
        lcfg, _ = learning_config(sess)
        e = _alias_note(sess, memsvc.Scope("template", sig), lcfg, mcfg, actor, workbook_id=workbook_id,
                        action=action, label=label, aliases=aliases, sheet=sheet, column=column, header=header)
        return [e] if e is not None else []

    return _run(do, s, "alias decision")


# ---------------------------------------------------------------------------------------------- corrections
def _keywords_hit(comment: str, keywords) -> bool:
    c = str(comment or "")
    for k in keywords or []:
        k = str(k or "").strip()
        if k and re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", c, flags=re.IGNORECASE):
            return True
    return False


def _unit_key(u: Any) -> str | None:
    if u in (None, ""):
        return None
    try:
        from eidos.copilot.units import normalize_unit

        norm, _dim = normalize_unit(u)
        if norm:
            return str(norm).strip().lower()
    except Exception:  # noqa: BLE001, S110 - unit registry unavailable: plain comparison
        pass
    return re.sub(r"[\s.]+", "", str(u)).lower()


def classify_reason(*, ai_value: Any, corrected_value: Any, ai_unit: Any = None, corrected_unit: Any = None,
                    comment: str | None = None, evidence: list[dict] | None = None, action: str = "correct",
                    rules: list[dict] | None = None, default: str = "other") -> str:
    """Deterministic reason code of a HITL #2 decision: the first matching ruleset rule (priority order)."""
    if rules is None:
        _cfg, rules = learning_config()
    ai, cv = _num(ai_value), _num(corrected_value)
    ratio = (ai / cv) if ai is not None and cv not in (None, 0.0) else None
    for r in rules:
        test = r.get("test")
        hit = False
        if test == "no_ai_value":
            hit = action == "correct" and ai_value in (None, "") and corrected_value not in (None, "")
        elif test == "ratio":
            tol = float(r.get("tolerance") or 0.0)
            hit = ratio is not None and any(abs(ratio - float(x)) <= tol * abs(float(x)) for x in r.get("ratios") or []
                                            if float(x))
        elif test == "power_of_ten":
            if ratio is not None and ratio > 0:
                n = round(math.log10(ratio))
                lo, hi = int(r.get("min_exponent") or 1), int(r.get("max_exponent") or 6)
                hit = lo <= abs(n) <= hi and abs(ratio / (10.0 ** n) - 1.0) <= float(r.get("tolerance") or 0.0)
            if not hit and r.get("unit_changed") and action == "correct":
                a, b = _unit_key(ai_unit), _unit_key(corrected_unit)
                hit = bool(a and b and a != b)
        elif test == "keywords":
            hit = _keywords_hit(comment or "", r.get("keywords"))
        if r.get("keywords") and test != "keywords" and not hit:
            hit = _keywords_hit(comment or "", r.get("keywords"))
        if hit and r.get("reason"):
            return str(r["reason"])
    return default


def correction_note(*, reason: str, requirement: dict, evidence: list[dict], comment: str | None,
                    values=(), lcfg: dict, mcfg: dict) -> str:
    """The reason-template note: requirement family, reason, the evidence that misled, the engineer's comment
    (values stripped). `values` (AI / corrected) are removed from every part."""
    tpl = lcfg.get("templates") or {}
    chars = int(lcfg.get("text_chars") or 120)

    def clean(x, limit=chars, numbers=False):
        return scrub(x, mcfg, lcfg, values=values, strip_numbers=numbers, limit=limit)

    dim = requirement.get("dimension") or {}
    label_part = (_fmt(tpl.get("correction_label"), kind=clean(dim.get("kind") or "location"),
                       label=clean(dim.get("label"))) if dim.get("label") else "")
    family = _fmt(tpl.get("correction_family"), sheet=clean(requirement.get("sheet_name") or "-"),
                  description=clean(requirement.get("description") or "-"),
                  unit=clean(requirement.get("unit") or "-"), label_part=label_part)
    reasons = tpl.get("reasons") or {}
    reason_text = reasons.get(reason) or reasons.get(str((lcfg.get("correction") or {}).get("default_reason")
                                                         or "other")) or reason
    items = [_fmt(tpl.get("evidence_item"), doc=clean(e.get("doc") or "-"), page=e.get("page") or "-")
             for e in evidence or []]
    items = list(dict.fromkeys(i for i in items if i))
    ev_part = (_fmt(tpl.get("correction_evidence"), evidence=_cap_list(items, int(
        (lcfg.get("correction") or {}).get("max_evidence") or 3))) if items else "")
    c = clean(comment, int(lcfg.get("comment_chars") or 200), numbers=True) if comment else ""
    comment_part = _fmt(tpl.get("correction_comment"), comment=c) if c else ""
    note = _fmt(tpl.get("correction"), family=family, reason_text=reason_text, evidence_part=ev_part,
                comment_part=comment_part)
    return _final(note, mcfg, lcfg, values=values)


def on_answer_reviewed(answer_id, action: str, *, actor: str = "engineer", comment: str | None = None,
                       s=None) -> list[dict]:
    """HITL #2 correct / viewer edit (-> correct) / reject committed: classify the reason and remember one note on
    the workbook's template scope and on the pack scope of each evidence document. Never raises."""
    def do(sess) -> list[dict]:
        from sqlalchemy import select

        from eidos.db.models import (
            AnswerEvidence,
            Document,
            DocumentVersion,
            EngineeringAnswer,
            EngineeringRequirement,
        )

        mcfg = memory_settings(sess)
        if not switch_on(mcfg, "learn_from_corrections"):
            return []
        lcfg, rules = learning_config(sess)
        cc = lcfg.get("correction") or {}
        if action not in (cc.get("actions") or []):
            return []
        a = sess.get(EngineeringAnswer, uuid.UUID(str(answer_id)))
        req = sess.get(EngineeringRequirement, a.requirement_id) if a is not None else None
        if a is None or req is None:
            return []
        ai = (a.value or {}).get("value") if isinstance(a.value, dict) else None
        ai_unit = (a.value or {}).get("unit") if isinstance(a.value, dict) else None
        corr = a.corrected_value if action == "correct" and isinstance(a.corrected_value, dict) else {}
        cv, cu = corr.get("value"), corr.get("unit")
        roles = list(cc.get("evidence_roles") or [])
        ev_rows = sess.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == a.id,
                                                            AnswerEvidence.role.in_(roles))
                               .order_by(AnswerEvidence.created_at, AnswerEvidence.id)).all()
        # evidence rows filled before details were captured carry no document: name it from its version
        missing = {r.document_version_id for r in ev_rows if r.document_version_id and not r.doc_number
                   and not ((r.details or {}).get("document") or {})}
        names = {vid: (title or fname) for vid, fname, title in sess.execute(
            select(DocumentVersion.id, Document.filename, Document.title)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id.in_(missing)))} if missing else {}
        evidence = []
        for r in ev_rows:
            doc = ((r.details or {}).get("document") or {})
            evidence.append({"version_id": str(r.document_version_id) if r.document_version_id else None,
                             "doc": r.doc_number or doc.get("doc_number") or doc.get("filename") or doc.get("title")
                             or names.get(r.document_version_id),
                             "page": r.page_number, "revision": r.revision})
        reason = classify_reason(ai_value=ai, corrected_value=cv, ai_unit=ai_unit, corrected_unit=cu,
                                 comment=comment, evidence=evidence, action=action, rules=rules,
                                 default=str(cc.get("default_reason") or "other"))
        values = [v for v in (ai, cv) if v not in (None, "")]
        content = correction_note(
            reason=reason, evidence=evidence[: int(cc.get("max_evidence") or 3)], comment=comment, values=values,
            requirement={"sheet_name": req.sheet_name, "dimension": req.dimension or {},
                         "description": req.description_normalized or req.description_raw,
                         "unit": req.unit_normalized or req.unit_raw}, lcfg=lcfg, mcfg=mcfg)
        kinds = set(cc.get("scopes") or [])
        scopes: list = []
        if "template" in kinds and (sig := header_signature(sess, req.workbook_id)):
            scopes.append(memsvc.Scope("template", sig))
        vids = _valid_uuids({e["version_id"] for e in evidence if e.get("version_id")})
        if "pack" in kinds and vids:
            docs = sess.scalars(select(DocumentVersion.document_id).where(
                DocumentVersion.id.in_([uuid.UUID(v) for v in vids]))).all()
            scopes += [memsvc.Scope("pack", d) for d in sorted({str(x) for x in docs if x})]
        topic = _fmt(cc.get("topic") or "correction_{reason}", reason=reason)
        src = {"kind": cc.get("source_kind") or "hitl_correction",
               "refs": {"answer_id": str(a.id), "requirement_id": str(req.id), "workbook_id": str(req.workbook_id),
                        "action": action, "reason": reason, "cell": f"{req.sheet_name}!{(req.target or {}).get('cell')}"}}
        out = []
        for sc in scopes:
            e = _remember(sess, sc, content, topic=topic, source=src, actor=actor, mcfg=mcfg)
            if e is not None:
                out.append(e)
        return out

    return _run(do, s, f"answer {action}")


# ---------------------------------------------------------------------------------------------- reading
@dataclass(frozen=True)
class MemoryContext:
    enabled: bool = False
    version: str = "none"
    text: str = ""  # the prompt block ("" when off / empty)
    scopes: tuple = ()

    def key_part(self) -> dict:
        """What joins the plan-cache key: nothing when memory is off or empty (keys unchanged)."""
        return {"memory": self.version} if self.enabled and self.version != "none" else {}


OFF = MemoryContext()
_LOCK = threading.Lock()
_CTX_MEMO: dict[tuple, tuple[float, MemoryContext]] = {}
_TEXT_MEMO: dict[tuple, str] = {}
_TEXT_MEMO_MAX = 256


def clear_memo() -> None:
    with _LOCK:
        _CTX_MEMO.clear()
        _TEXT_MEMO.clear()


def _db_key() -> str:
    try:
        from eidos.settings import get_settings

        return str(get_settings().database_url)
    except Exception:  # noqa: BLE001
        return ""


def prompt_block(files: dict[str, str], lcfg: dict) -> str:
    """Rendered memory files -> one prompt block ("\\n<header>\\n<notes>\\n"), kinds in the reading order."""
    rd = lcfg.get("reading") or {}
    order = list(rd.get("kinds") or [])

    def rank(path: str) -> tuple:
        kind = path.split("/")[2] if path.count("/") >= 3 else ""
        return (order.index(kind) if kind in order else len(order), 0 if path.endswith("/AGENTS.md") else 1, path)

    parts = []
    for p in sorted(files, key=rank):
        body = "\n".join(ln for ln in files[p].splitlines() if not ln.startswith("More notes (read_file"))
        parts.append(body.strip())
    text = "\n\n".join(x for x in parts if x)
    if not text:
        return ""
    cap = int(rd.get("max_chars") or 6000)
    if len(text) > cap:
        text = text[: cap - 1].rstrip() + "…"
    return f"\n{rd.get('header') or ''}\n{text}\n"


def context_for(req=None, *, workbook_id=None, version_ids=None) -> MemoryContext:
    """The memory a Copilot model call reads for this requirement: template (workbook header signature) + pack
    (evidence versions: `version_ids`, else the workbook's evidence_version_ids) + global. OFF (no memory table
    read) unless memory.enabled and memory.copilot.plan_hints. Memoized for MEMO_TTL_S per workbook / version
    set, and the rendered text per memory_version."""
    mcfg = memory_settings()
    if not switch_on(mcfg, "plan_hints"):
        return OFF
    wid = workbook_id if workbook_id is not None else getattr(req, "workbook_id", None)
    vkey = tuple(sorted(_valid_uuids(version_ids))) if version_ids is not None else None
    db = _db_key()
    key = (db, str(wid or ""), vkey)
    now = time.monotonic()
    with _LOCK:
        hit = _CTX_MEMO.get(key)
        if hit and now - hit[0] < MEMO_TTL_S:
            return hit[1]
    try:
        from eidos.db.session import session_scope

        with session_scope() as s:
            lcfg, _ = learning_config(s)
            kinds = set((lcfg.get("reading") or {}).get("kinds") or [])
            sig = header_signature(s, wid) if wid else None
            vids = list(vkey) if vkey is not None else _workbook_versions(s, wid)
            scopes = [sc for sc in memsvc.scopes_for(s, version_ids=vids, header_signature=sig, cfg=mcfg)
                      if sc.kind in kinds]
            version = memsvc.memory_version(s, scopes)
            tkey = (db, tuple(scopes), version)
            with _LOCK:
                text = _TEXT_MEMO.get(tkey)
            if text is None:
                text = prompt_block(memsvc.render(s, scopes, mcfg), lcfg) if version != "none" else ""
                with _LOCK:
                    if len(_TEXT_MEMO) >= _TEXT_MEMO_MAX:
                        _TEXT_MEMO.clear()
                    _TEXT_MEMO[tkey] = text
        ctx = MemoryContext(enabled=True, version=version, text=text, scopes=tuple(scopes))
    except Exception as e:  # noqa: BLE001 - memory is a hint; a failure means no hint, never a failed call
        log.warning("copilot memory unavailable: %s", e)
        return OFF
    with _LOCK:
        _CTX_MEMO[key] = (now, ctx)
    return ctx


def with_memory(user_prompt: str, memory_text: str) -> str:
    """The memory block in a user prompt: already there through the template's {memory} placeholder, else
    appended (a DB template seeded before the placeholder existed). Unchanged when the block is empty."""
    if not memory_text or memory_text.strip() in user_prompt:
        return user_prompt
    return user_prompt.rstrip("\n") + "\n" + memory_text


__all__ = ["DEFAULTS", "DEFAULT_RULES", "OFF", "MemoryContext", "classify_reason", "clear_memo", "context_for",
           "correction_note", "header_signature", "learning_config", "memory_settings", "on_alias_decision",
           "on_answer_reviewed", "on_schema_approved", "prompt_block", "scrub", "sheet_note", "switch_on",
           "with_memory"]
