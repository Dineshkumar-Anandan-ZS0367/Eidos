"""Evidence pipeline v2, step 3 - consolidate (deterministic, no model call): the per-channel results of the fanout
(eidos.rag.fanout) become ONE evidence brief per sub-question, registered as request-local handles
(eidos.rag.tools.EvidenceRegistry) for the agent.

    consolidate(plan, fan, ctx, cfg) -> Brief

Rules (docs/RAG_PIPELINE_V2.md):
- merge + dedupe: the same evidence (EvidenceRegistry.key_of: object / row / entity / page / region / table)
  counts once per sub-question however many channels found it; its channel ranks are kept;
- score: weighted reciprocal rank over the channels that found it (rrf_k), x (1 + multi_channel_bonus) per extra
  channel, x (1 + corroboration_bonus) when its page has BOTH text evidence (text / graph channel) and drawing
  evidence (visual channel, a subject sheet, a drawing view or page image), x (1 + value_corroboration_bonus) when
  a value it states (number + unit) is also printed in the drawing evidence of the same page;
- registration: subject sheets first (they drive SHEET_RULE), census pages, then each sub-question's best items in
  turn (at least min_per_sub each, max_handles in all) - the registry cap of 40 keeps room for tool follow-ups;
  evidence whose sheet title block names ANOTHER subject than the one asked about is set aside
  (eidos.rag.tools.names_subject, same as the agent's tools); graph neighbours are registered with the hit they
  were expanded from (the citation gate's endpoint rule);
- conflicts: for value_unit sub-questions with a field (never for compare): numbers with a unit printed after a
  field term in evidence that names the subject; different values in one unit -> kind "value", only different
  units -> kind "unit" (may be a conversion). Listed for the agent to check and state;
- gaps: sub-questions with no evidence in any channel (and no census), with what each channel did."""

from __future__ import annotations

import dataclasses
import logging
import re
import uuid
from typing import Any

from eidos.rag.citations import _get, evidence_kind
from eidos.rag.tools import EvidenceRegistry, describe, names_subject

log = logging.getLogger(__name__)

DEFAULTS: dict = {
    "max_handles": 20,               # handles of the sub-question evidence (registry cap is 40 in all)
    "min_per_sub": 3,
    "sheet_handles": 3,
    "census_pages": 5,               # census pages registered as handles (the full tag list is in the brief)
    "census_tags_in_brief": 80,
    "rrf_k": 60,
    "channel_weights": {"graph": 1.0, "graph_linked": 0.6, "text": 1.0, "visual": 1.0, "sheet": 1.0},
    "multi_channel_bonus": 0.25,
    "corroboration_bonus": 0.5,
    "value_corroboration_bonus": 0.25,
    "conflict_window_chars": 80,
    # unit spellings -> canonical unit (generic engineering units; extend in the profile rag.v2.consolidate.units)
    "units": {
        "m3/h": "m3/h", "m³/h": "m3/h", "m3/hr": "m3/h", "m3ph": "m3/h", "cum/h": "m3/h", "cum/hr": "m3/h",
        "l/s": "l/s", "lps": "l/s", "l/min": "l/min", "lpm": "l/min", "kg/h": "kg/h", "kg/hr": "kg/h",
        "t/h": "t/h", "tph": "t/h", "bar": "bar", "barg": "bar(g)", "bar(g)": "bar(g)", "bara": "bar(a)",
        "kg/cm2": "kg/cm2", "kg/cm²": "kg/cm2", "kg/cm2g": "kg/cm2(g)", "kpa": "kPa", "mpa": "MPa", "psi": "psi",
        "psig": "psi(g)", "mmwc": "mmWC", "°c": "°C", "degc": "°C", "deg c": "°C", "kw": "kW", "mw": "MW",
        "kva": "kVA", "hp": "hp", "kv": "kV", "v": "V", "a": "A", "hz": "Hz", "rpm": "rpm", "mm": "mm", "cm": "cm",
        "m": "m", "km": "km", "kg": "kg", "mt": "t", "t": "t", "%": "%", "m2": "m2", "m²": "m2", "sqm": "m2",
        "m3": "m3", "m³": "m3", "cum": "m3", "l": "l", "litre": "l", "litres": "l", "nos": "nos",
    },
}

TEXT_CHANNELS = ("text", "graph", "graph_linked")
DRAWING_CHANNELS = ("visual", "sheet")
_NUM = r"(?<![\w.])(\d+(?:[.,]\d+)?)"


@dataclasses.dataclass
class Item:
    cand: Any
    key: tuple
    channels: dict = dataclasses.field(default_factory=dict)  # channel -> best rank (1-based)
    seed: Any = None  # graph neighbour: the hit it was expanded from
    score: float = 0.0
    corroborated: bool = False
    value_corroborated: bool = False
    values: list = dataclasses.field(default_factory=list)  # [(number, canonical unit, printed)]
    handle: str | None = None

    @property
    def page(self) -> str | None:
        p = _get(self.cand, "page_id")
        return str(p) if p else None


@dataclasses.dataclass
class SubBrief:
    index: int
    question: str
    field: str
    answer_form: str
    channels: dict  # name -> summary (hits, skipped, error, note)
    items: list[Item]
    handles: list[str] = dataclasses.field(default_factory=list)
    gap: str | None = None
    merged_in: int = 0


@dataclasses.dataclass
class Brief:
    plan: dict
    subs: list[SubBrief]
    sheet_handles: list[str]
    census: dict | None
    census_handles: list[str]
    conflicts: list[dict]
    gaps: list[dict]
    stats: dict
    text: str = ""

    @property
    def handles(self) -> list[str]:
        out = [*self.sheet_handles, *self.census_handles]
        for s in self.subs:
            out += [h for h in s.handles if h not in out]
        return out

    def summary(self) -> dict:
        return {"sub_questions": [{"index": s.index, "question": s.question, "handles": s.handles,
                                   "gap": s.gap, "merged_in": s.merged_in, "unique": len(s.items),
                                   "corroborated": [i.handle for i in s.items if i.handle and i.corroborated]}
                                  for s in self.subs],
                "sheet_handles": self.sheet_handles, "census_handles": self.census_handles,
                "conflicts": self.conflicts, "gaps": self.gaps, "stats": self.stats}


# ---------------------------------------------------------------------------------------------- values
def _unit_rx(units: dict) -> re.Pattern:
    alts = sorted(units, key=len, reverse=True)
    return re.compile(_NUM + r"\s*(" + "|".join(re.escape(u) for u in alts) + r")(?![\w/²³])", re.IGNORECASE)


def extract_values(text: str, units: dict, rx: re.Pattern | None = None) -> list[tuple[float, str, str, int]]:
    """(number, canonical unit, printed, position) of every number + unit in a text."""
    rx = rx or _unit_rx(units)
    out = []
    low = {k.lower(): v for k, v in units.items()}
    for m in rx.finditer(text or ""):
        raw = m.group(1)
        try:
            num = float(raw.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+", raw) else raw.replace(",", "."))
        except ValueError:
            continue
        out.append((num, low.get(m.group(2).lower(), m.group(2)), m.group(0).strip(), m.start()))
    return out


def _field_terms(field: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (field or "").lower()) if len(t) >= 3]


def _norm_ident(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def _names_subject_ids(c: Any, idents: list[str]) -> bool:
    if not idents:
        return True
    blob = _norm_ident(" ".join(str(_get(c, k) or "") for k in ("text", "title", "doc_number")))
    return any(_norm_ident(i) and _norm_ident(i) in blob for i in idents)


def field_values(c: Any, field: str, idents: list[str], cfg: dict, rx: re.Pattern) -> list[tuple[float, str, str]]:
    """Values printed within conflict_window_chars after a field term, in evidence that names the subject."""
    terms = _field_terms(field)
    text = str(_get(c, "text") or "")
    if not terms or not text or not _names_subject_ids(c, idents):
        return []
    low = text.lower()
    w = int(cfg.get("conflict_window_chars") or 80)
    starts = [m.end() for t in terms for m in re.finditer(re.escape(t), low)]
    if not starts:
        return []
    vals = extract_values(text, cfg["units"], rx)
    out = []
    for s in starts:  # the nearest value after each field term ("capacity 50 m3/h at 4 bar" -> 50 m3/h)
        near = [(pos - s, num, unit, printed) for num, unit, printed, pos in vals if 0 <= pos - s <= w]
        if near:
            _, num, unit, printed = min(near)
            if (num, unit, printed) not in out:
                out.append((num, unit, printed))
    return out


# ---------------------------------------------------------------------------------------------- merge
def _merge(sub, sheets: list) -> tuple[list[Item], int]:
    """Items of one sub-question (deduplicated across channels) and how many raw results went in."""
    items: dict[tuple, Item] = {}
    n_in = 0

    def add(c, channel: str, rank: int, seed=None):
        nonlocal n_in
        n_in += 1
        k = EvidenceRegistry.key_of(c)
        it = items.get(k)
        if it is None:
            it = items[k] = Item(cand=c, key=k, seed=seed)
        if channel not in it.channels or rank < it.channels[channel]:
            it.channels[channel] = rank

    for name, ch in sub.channels.items():
        for r, c in enumerate(ch.hits, 1):
            add(c, name, r)
        for r, (c, seed) in enumerate(ch.linked, 1):
            add(c, "graph_linked", r, seed=seed)
    for r, c in enumerate(sheets, 1):
        if EvidenceRegistry.key_of(c) in items:  # a sheet found by a channel of this sub-question too
            add(c, "sheet", r)
    return list(items.values()), n_in


def _is_drawing(it: Item) -> bool:
    return bool(set(it.channels) & set(DRAWING_CHANNELS)) or evidence_kind(it.cand) in (
        "drawing_view", "page_image", "vision_observation")


def _score(items: list[Item], cfg: dict, rx: re.Pattern) -> None:
    k = float(cfg.get("rrf_k") or 60)
    weights = cfg.get("channel_weights") or {}
    text_pages = {it.page for it in items if it.page and set(it.channels) & set(TEXT_CHANNELS)}
    draw_pages = {it.page for it in items if it.page and _is_drawing(it)}
    drawing_text: dict[str, str] = {}
    for it in items:
        if it.page and _is_drawing(it):
            drawing_text[it.page] = drawing_text.get(it.page, "") + " " + str(_get(it.cand, "text") or "")
    for it in items:
        s = sum(float(weights.get(ch, 1.0)) / (k + r) for ch, r in it.channels.items())
        s *= 1 + float(cfg.get("multi_channel_bonus") or 0) * max(0, len(it.channels) - 1)
        it.corroborated = bool(it.page and it.page in text_pages and it.page in draw_pages)
        if it.corroborated:
            s *= 1 + float(cfg.get("corroboration_bonus") or 0)
        if it.page and not _is_drawing(it):
            it.values = [(n, u, p) for n, u, p, _ in extract_values(str(_get(it.cand, "text") or ""), cfg["units"], rx)]
            dtext = drawing_text.get(it.page, "")
            if dtext and any(n == v[0] and u == v[1] for n, u, _p in it.values
                             for v in extract_values(dtext, cfg["units"], rx)):
                it.value_corroborated = True
                s *= 1 + float(cfg.get("value_corroboration_bonus") or 0)
        it.score = s
    items.sort(key=lambda it: -it.score)


# ---------------------------------------------------------------------------------------------- census handles
def census_candidates(census: dict, n: int) -> list:
    """Page Candidates of the census pages with the most counted tags (text = the tags on that page)."""
    pages = (census or {}).get("by_page") or []
    if not pages or n <= 0:
        return []
    pick = pages[:n]
    resolved: dict[str, Any] = {}
    try:
        from eidos.db.session import session_scope
        from eidos.rag.evidence import EvidenceRef, resolve

        refs = []
        for p in pick:
            try:
                refs.append(EvidenceRef("page", uuid.UUID(str(p["page_id"]))))
            except (TypeError, ValueError):
                continue
        if refs:
            with session_scope() as s:
                resolved = {str(_get(c, "page_id")): c for c in resolve(s, refs)}
    except Exception as e:  # noqa: BLE001 - bare page candidates below
        log.debug("census page resolve failed: %s", e)
    out = []
    for p in pick:
        text = f"Census tags counted on this page ({len(p['tags'])}): " + ", ".join(p["tags"])
        fields = {"text": text, "channels": {"census": {"rank": 1, "raw": len(p["tags"])}},
                  "object_type": "census_tags", "title": f"census: {len(p['tags'])} tag(s)", "origin": "direct"}
        base = resolved.get(str(p["page_id"]))
        if base is not None and dataclasses.is_dataclass(base):
            out.append(dataclasses.replace(base, **fields))
            continue
        try:
            from eidos.rag.evidence import Candidate, EvidenceRef

            out.append(Candidate(ref=EvidenceRef("page", uuid.UUID(str(p["page_id"])))
                                 if _is_uuid(p["page_id"]) else _PageRef(str(p["page_id"])),
                                 document_id=None, document_version_id=str(p.get("version_id") or ""),
                                 doc_number=p.get("doc"), document_title=None, page_id=str(p["page_id"]),
                                 page_number=p.get("page_number"), pack_page_number=None, printed_label=None,
                                 region_id=None, bbox=None, **fields))
        except Exception as e:  # noqa: BLE001
            log.debug("census candidate failed: %s", e)
    return out


@dataclasses.dataclass(frozen=True)
class _PageRef:
    id: str
    kind: str = "page"

    def key(self) -> tuple[str, str]:
        return (self.kind, self.id)


def _is_uuid(x: Any) -> bool:
    try:
        uuid.UUID(str(x))
        return True
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------------------------- consolidate
def consolidate(plan: dict, fan, ctx, cfg: dict | None = None) -> Brief:
    """Merge, score, register and describe the fanout's evidence (see the module docstring)."""
    cfg = {**DEFAULTS, **(cfg or {})}
    cfg["units"] = {**DEFAULTS["units"], **(cfg.get("units") or {})}
    rx = _unit_rx(cfg["units"])
    reg: EvidenceRegistry = ctx.registry
    subj = plan.get("subject") or {}
    idents = list(dict.fromkeys([*subj.get("tags", []), *subj.get("drawing_numbers", [])]))
    set_aside = 0

    def keep(c) -> bool:
        nonlocal set_aside
        if ctx.subjects and names_subject(c, ctx.subjects) is False:
            set_aside += 1
            return False
        return True

    # 1. subject sheets
    sheet_handles: list[str] = []
    for c in list(fan.sheets or [])[: int(cfg.get("sheet_handles") or 3)]:
        h = reg.register(c)
        if h and h not in sheet_handles:
            sheet_handles.append(h)
    # 2. census pages
    census_handles: list[str] = []
    census = fan.census
    if census and census.get("applied") and census.get("count"):
        for c in census_candidates(census, int(cfg.get("census_pages") or 5)):
            h = reg.register(c, key=("census", str(_get(c, "page_id"))))
            if h:
                census_handles.append(h)
        for p, h in zip(census.get("by_page") or [], census_handles, strict=False):
            p["handle"] = h
    # 3. sub-questions
    subs: list[SubBrief] = []
    for sub, sq in zip(fan.subs, plan["sub_questions"], strict=False):
        items, n_in = _merge(sub, fan.sheets or [])
        items = [it for it in items if keep(it.cand)]
        _score(items, cfg, rx)
        subs.append(SubBrief(index=sub.index, question=sub.question, field=sq.get("field") or "",
                             answer_form=sq.get("answer_form") or plan.get("answer_form") or "text",
                             channels={k: c.summary() for k, c in sub.channels.items()}, items=items,
                             merged_in=n_in))
    budget = int(cfg.get("max_handles") or 20)
    per = max(int(cfg.get("min_per_sub") or 3), budget // max(1, len(subs)))
    used = 0
    cursor = {s.index: 0 for s in subs}
    progress = True
    while used < budget and progress:  # round robin over the sub-questions, best items first
        progress = False
        for s in subs:
            if used >= budget or len(s.handles) >= per:
                continue
            while cursor[s.index] < len(s.items):
                it = s.items[cursor[s.index]]
                cursor[s.index] += 1
                frm = None
                if it.seed is not None:  # a graph neighbour: its seed first (citation gate endpoint rule)
                    frm = reg.register(it.seed)
                h = reg.register(it.cand, **({"from": frm} if frm else {}))
                if h is None:
                    break
                it.handle = h
                if h not in s.handles:
                    s.handles.append(h)
                    used += 1
                    progress = True
                    break
    if set_aside:
        ctx.set_aside += set_aside
    # 4. conflicts and gaps
    conflicts: list[dict] = []
    intent = plan.get("intent")
    for s in subs:
        if s.answer_form != "value_unit" or not s.field or intent == "compare":
            continue
        by_val: dict[tuple, list[str]] = {}
        for it in s.items:
            if not it.handle:
                continue
            for num, unit, _p in field_values(it.cand, s.field, idents, cfg, rx):
                hs = by_val.setdefault((num, unit), [])
                if it.handle not in hs:
                    hs.append(it.handle)
        if len(by_val) < 2:
            continue
        units = {u for _, u in by_val}
        multi = any(sum(1 for (_, u2) in by_val if u2 == u) > 1 for u in units)
        conflicts.append({"sub_question": s.index, "field": s.field, "kind": "value" if multi else "unit",
                          "values": [{"value": _fmt(n), "unit": u, "handles": hs}
                                     for (n, u), hs in sorted(by_val.items(), key=lambda x: (x[0][1], x[0][0]))]})
    census_sq = bool(census and census.get("applied") and census.get("count"))
    gaps = []
    for s in subs:
        if s.handles or (census_sq and s.answer_form in ("count", "list")):
            continue
        why = "; ".join(f"{k}: " + (v.get("error") or v.get("skipped") or v.get("note") or f"{v.get('hits', 0)} hit(s)")
                        for k, v in s.channels.items())
        s.gap = "no evidence in any channel" if not s.items else "evidence set aside or handle limit reached"
        gaps.append({"sub_question": s.index, "question": s.question, "reason": s.gap, "channels": why})
    corroborated = sum(1 for s in subs for it in s.items if it.handle and it.corroborated)
    stats = {"merged_in": sum(s.merged_in for s in subs), "unique": sum(len(s.items) for s in subs),
             "registered": len(reg), "corroborated": corroborated, "set_aside": set_aside,
             "duplicates": sum(s.merged_in - len(s.items) for s in subs)}
    brief = Brief(plan=plan, subs=subs, sheet_handles=sheet_handles, census=census,
                  census_handles=census_handles, conflicts=conflicts, gaps=gaps, stats=stats)
    brief.text = render_brief(brief, reg, cfg)
    return brief


def _fmt(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else f"{n:g}"


def _channel_text(name: str, v: dict) -> str:
    if v.get("error"):
        return f"{name} error"
    if v.get("skipped"):
        return f"{name} skipped ({v['skipped']})"
    n = int(v.get("hits") or 0) + int(v.get("linked") or 0)
    return f"{name} {n}" + (f" ({v['note']})" if v.get("note") and not n else "")


def render_brief(b: Brief, reg: EvidenceRegistry, cfg: dict) -> str:
    """The evidence brief the agent reads (the {evidence} slot of prompt rag_agent)."""
    p = b.plan
    subj = p.get("subject") or {}
    out = [f"Evidence brief: intent {p.get('intent')}, answer form {p.get('answer_form')}."]
    named = [f"{k.replace('_', ' ')} " + ", ".join(subj[k]) for k in ("tags", "drawing_numbers", "sheets",
                                                                     "buildings", "equipment") if subj.get(k)]
    if subj.get("area"):
        named.append(f"area {subj['area']}")
    if named:
        out.append("Subject: " + "; ".join(named) + ".")
    if b.sheet_handles:
        out.append("Sheets whose title block names the subject:")
        out += ["  " + describe(h, reg.get(h)) for h in b.sheet_handles]
    for s in b.subs:
        head = f"\nSub-question {s.index}: {s.question}"
        bits = [x for x in (f"field: {s.field}" if s.field else "", f"answer form {s.answer_form}") if x]
        out.append(head + f" ({'; '.join(bits)})")
        out.append("  sources: " + " · ".join(_channel_text(k, v) for k, v in s.channels.items()))
        if s.gap:
            out.append(f"  GAP: {s.gap}.")
        by_h = {it.handle: it for it in s.items if it.handle}
        for h in s.handles:
            it = by_h.get(h)
            line = "  " + describe(h, reg.get(h)).replace("\n", "\n  ")
            if it is not None:
                tags = ["found by " + "+".join(sorted(it.channels))]
                if it.corroborated:
                    tags.append("corroborated: text and drawing evidence on the same page")
                if it.value_corroborated:
                    tags.append("its value is also printed on the drawing")
                line += "\n      (" + "; ".join(tags) + ")"
            out.append(line)
    c = b.census
    if c:
        if c.get("applied"):
            spec = c.get("spec") or {}
            what = "; ".join(x for x in (
                f"devices {', '.join(spec.get('devices') or [])}" if spec.get("devices") else "",
                f"variables {', '.join(spec.get('variables') or [])}" if spec.get("variables") else "",
                f"codes {', '.join(spec.get('codes') or [])}" if spec.get("codes") else "",
                f"differential {spec['differential']}" if spec.get("differential") is not None else "",
                f"units {', '.join(c.get('units') or [])}" if c.get("units") else "all units") if x)
            out.append(f"\nCensus (exhaustive: every tag printed on the {c.get('pages_read', 0)} page(s) read, "
                       f"not top-k search): {c.get('count', 0)} instrument(s) [{what}]. One instrument per tag "
                       "identity; duplicate printings count once.")
            n = int(cfg.get("census_tags_in_brief") or 80)
            tags = c.get("tags") or []
            out.append("  tags: " + ", ".join(tags[:n]) + (f" … (+{len(tags) - n} more)" if len(tags) > n else ""))
            if c.get("excluded_total"):
                out.append(f"  excluded (status, e.g. DELETED): {c['excluded_total']}: "
                           + ", ".join(f"{e['tag']} (p.{e['page_number']})" for e in (c.get("excluded") or [])[:10]))
            if c.get("grounding"):
                out.append("  spec adjusted to the documents: " + "; ".join(c["grounding"])[:400])
            if b.census_handles:
                out.append("  pages (cite these for the count):")
                out += ["  " + describe(h, reg.get(h), 400).replace("\n", "\n  ") for h in b.census_handles]
            rest = (c.get("by_page") or [])[len(b.census_handles):]
            if rest:
                out.append(f"  {len(rest)} more page(s) with counted tags: "
                           + ", ".join(f"p.{p['page_number']}" for p in rest[:30]))
        else:
            out.append(f"\nCensus not used: {c.get('skipped')}.")
    if b.conflicts:
        out.append("\nPossible conflicts (check the cited evidence; state the ones it confirms):")
        for x in b.conflicts:
            vals = " vs ".join(f"{v['value']} {v['unit']} " + "".join(f"[{h}]" for h in v["handles"])
                               for v in x["values"])
            note = " (different units: may be a conversion)" if x["kind"] == "unit" else ""
            out.append(f"  - sub-question {x['sub_question']} {x['field']}: {vals}{note}")
    if b.gaps:
        out.append("\nGaps (no evidence found): " + "; ".join(
            f"sub-question {g['sub_question']} ({g['channels']})" for g in b.gaps))
    return "\n".join(out)


__all__ = ["DEFAULTS", "Brief", "Item", "SubBrief", "census_candidates", "consolidate", "extract_values",
           "field_values", "render_brief"]
