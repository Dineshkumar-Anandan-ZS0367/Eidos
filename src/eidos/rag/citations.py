"""Citation gate and citation mapping for the Evidence agent.

The agent answers with claims that cite request-local handles (E1..En, see eidos.rag.tools.EvidenceRegistry):
    {answer, claims: [{text, evidence: [E#], basis: drawing_shows|text_states|inferred}],
     insufficient_evidence, unresolved, conflicts}

gate(final, registry) checks it structurally:
- every cited handle exists (unknown handles are stripped from claims and from the answer text);
- every claim keeps at least one handle (an abstention with insufficient_evidence and no claims is allowed);
- `drawing_shows` needs a visual handle (visual / visual_grounded / vision_observation origin, a region, or a
  visual channel hit);
- a claim resting only on graph-expanded evidence must also cite the endpoint it was expanded from (added
  automatically when the registry knows it, else the claim is rejected).

render(...) maps the handles to [1..k] and builds citation dicts compatible with eidos.query.answer._citation
(+ evidence_kind, basis, channels, image_url, handle, origin, status) so eidos.api.chat.build_source works unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from eidos.query import answer as ans

BASES = ("drawing_shows", "text_states", "inferred")
VISUAL_ORIGINS = ("visual", "visual_grounded", "vision_observation")
VIEW_KINDS = ("region",)

FINAL_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "claims": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"},
                           "evidence": {"type": "array", "items": {"type": "string"}},
                           "basis": {"type": "string", "enum": list(BASES)}},
            "required": ["text", "evidence", "basis"]}},
        "insufficient_evidence": {"type": "boolean"},
        "unresolved": {"type": "array", "items": {"type": "string"}},
        "conflicts": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer", "claims", "insufficient_evidence"],
}

_HANDLE = re.compile(r"\b[Ee](\d{1,3})\b")
_MARKER = re.compile(r"\[\s*([Ee]\d{1,3}(?:\s*[,;/ ]\s*[Ee]?\d{1,3})*)\s*\]")


# ---------------------------------------------------------------------------------------------- candidates
def _get(c: Any, k: str, default=None):
    return c.get(k, default) if isinstance(c, dict) else getattr(c, k, default)


def ref_kind(c: Any) -> str | None:
    ref = _get(c, "ref")
    return _get(ref, "kind") if ref is not None else None


def ref_id(c: Any) -> str | None:
    ref = _get(c, "ref")
    v = _get(ref, "id") if ref is not None else None
    return str(v) if v is not None else None


def is_visual(c: Any) -> bool:
    return (_get(c, "origin") in VISUAL_ORIGINS or ref_kind(c) in VIEW_KINDS
            or "visual" in (_get(c, "channels") or {}))


def evidence_kind(c: Any) -> str:
    origin, kind = _get(c, "origin"), ref_kind(c)
    if origin == "vision_observation":
        return "vision_observation"
    if kind == "region" or (origin in VISUAL_ORIGINS and _get(c, "region_id")):
        return "drawing_view"
    if origin in VISUAL_ORIGINS or kind == "page":
        return "page_image"
    return {"row": "table_row", "table": "table", "entity": "entity", "toc_node": "section"}.get(kind or "", "text")


def result_dict(c: Any) -> dict:
    """A Candidate as an eidos.query.retrieval.hydrate()-style result (what answer._citation / _loc read):
    Candidate.to_result() when the candidate carries its hydrated row (package A), else mapped from the fields."""
    if callable(getattr(c, "to_result", None)) and getattr(c, "result", None):
        r = c.to_result()
        r["text"] = _get(c, "text") or r.get("text") or ""  # a vision observation replaces the text
        r["document_version_id"] = _get(c, "document_version_id") or r.get("document_version_id")
        if not isinstance(r.get("evidence"), dict):
            r["evidence"] = {"page_id": _get(c, "page_id"), "region": None}
        r.setdefault("bbox", _get(c, "bbox"))
        if r.get("view") is None and evidence_kind(c) == "drawing_view":
            r["view"] = {"label": _get(c, "title"), "region_id": _get(c, "region_id")}
        return r
    kind, rid = ref_kind(c), ref_id(c)
    path = [str(p) for p in (_get(c, "section_path") or []) if p]
    region_id, bbox = _get(c, "region_id"), _get(c, "bbox")
    doc_number, title = _get(c, "doc_number"), _get(c, "title")
    toc = None
    if kind == "toc_node":
        toc = {"id": rid, "doc_number": doc_number, "title": title}
    elif doc_number or _get(c, "document_title"):
        toc = {"id": None, "doc_number": doc_number, "title": _get(c, "document_title")}
    view = {"label": title or _get(c, "printed_label"), "region_id": region_id} \
        if kind == "region" or evidence_kind(c) == "drawing_view" else None
    via = list(_get(c, "via") or [])
    return {"object_id": rid if kind == "object" else None, "entity_id": rid if kind == "entity" else None,
            "table_row_id": rid if kind == "row" else None, "object_type": _get(c, "object_type") or kind,
            "page_number": _get(c, "page_number"), "pack_page_number": _get(c, "pack_page_number"),
            "printed_label": _get(c, "printed_label"),
            "evidence": {"page_id": _get(c, "page_id"),
                         "region": {"id": region_id, "bbox": bbox} if region_id else None},
            "view": view, "bbox": bbox, "toc_node": toc, "section": " › ".join(path) or None, "section_path": path,
            "text": _get(c, "text") or "", "graph": {"via": via} if _get(c, "origin") == "graph_expanded" or via
            else None, "uncertain": bool(_get(c, "uncertain")),
            "document_version_id": _get(c, "document_version_id")}


def citation(c: Any, n: int, *, handle: str | None = None, basis: str | None = None, max_chars: int = 900) -> dict:
    r = result_dict(c)
    uncertain = bool(_get(c, "uncertain")) or _get(c, "status") == "needs_review"
    e = {"n": n, "result": r, "text": (r["text"] or "")[:max_chars], "loc": ans._loc(r), "uncertain": uncertain}
    out = ans._citation(e)
    out.update({"evidence_kind": evidence_kind(c), "basis": basis, "channels": dict(_get(c, "channels") or {}),
                "image_url": _get(c, "image_url"), "handle": handle, "origin": _get(c, "origin"),
                "status": _get(c, "status"), "document_version_id": _get(c, "document_version_id")})
    if not out.get("page_id"):
        out["page_id"] = _get(c, "page_id")
    return out


# ---------------------------------------------------------------------------------------------- gate
def norm_handle(x: Any) -> str | None:
    if isinstance(x, int):
        return f"E{x}"
    m = _HANDLE.search(str(x or ""))
    return f"E{int(m.group(1))}" if m else None


def handles_in(text: str) -> list[str]:
    out: list[str] = []
    for m in _MARKER.finditer(text or ""):
        for part in re.split(r"[,;/ ]+", m.group(1)):
            h = norm_handle(part if part[:1] in "Ee" else f"E{part}")
            if h and h not in out:
                out.append(h)
    return out


@dataclass
class GateResult:
    ok: bool
    final: dict
    errors: list[str] = field(default_factory=list)
    stripped: list[str] = field(default_factory=list)
    added_endpoints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "stripped": self.stripped,
                "added_endpoints": self.added_endpoints}


def _strs(v: Any) -> list[str]:
    if not v:
        return []
    if isinstance(v, (str, dict)):
        v = [v]
    out = []
    for x in v:
        t = x.get("text") or x.get("description") if isinstance(x, dict) else x
        if t and str(t).strip():
            out.append(str(t).strip())
    return out


def normalize_final(final: Any) -> dict:
    if isinstance(final, str):
        final = {"answer": final}
    final = final if isinstance(final, dict) else {}
    claims = []
    for cl in final.get("claims") or []:
        if isinstance(cl, str):
            cl = {"text": cl, "evidence": handles_in(cl)}
        if not isinstance(cl, dict):
            continue
        ev = cl.get("evidence") or cl.get("handles") or cl.get("citations") or []
        if isinstance(ev, (str, int)):
            ev = [ev]
        hs: list[str] = []
        for x in ev:
            s = str(x).strip("[] ")
            found = [f"E{x}"] if isinstance(x, int) else [f"E{int(p)}" for p in _HANDLE.findall(s)]
            if not found and s.isdigit():
                found = [f"E{int(s)}"]
            for h in found:
                if h not in hs:
                    hs.append(h)
        basis = str(cl.get("basis") or "text_states").strip().lower()
        claims.append({"text": str(cl.get("text") or "").strip(), "evidence": hs,
                       "basis": basis if basis in BASES else "text_states"})
    return {"answer": str(final.get("answer") or "").strip(), "claims": claims,
            "insufficient_evidence": bool(final.get("insufficient_evidence")),
            "unresolved": _strs(final.get("unresolved")), "conflicts": _strs(final.get("conflicts"))}


def strip_markers(text: str, valid) -> str:
    def sub(m):
        keep = [h for h in handles_in(m.group(0)) if h in valid]
        return "".join(f"[{h}]" for h in keep)
    return re.sub(r"\s+([.,;:])", r"\1", _MARKER.sub(sub, text or "")).strip()


def gate(final: Any, registry) -> GateResult:
    f = normalize_final(final)
    errors: list[str] = []
    stripped: list[str] = []
    added: list[str] = []
    for i, cl in enumerate(f["claims"], 1):
        bad = [h for h in cl["evidence"] if not registry.has(h)]
        stripped += [h for h in bad if h not in stripped]
        cl["evidence"] = [h for h in cl["evidence"] if registry.has(h)]
        if not cl["text"]:
            errors.append(f"claim {i} has no text")
        if not cl["evidence"]:
            errors.append(f"claim {i} cites no valid evidence handle" + (f" ({', '.join(bad)} do not exist)"
                                                                       if bad else ""))
            continue
        cands = [registry.get(h) for h in cl["evidence"]]
        if cl["basis"] == "drawing_shows" and not any(is_visual(c) for c in cands):
            errors.append(f"claim {i} says the drawing shows it but cites no drawing view, page image or "
                          "vision observation")
        if all(_get(c, "origin") == "graph_expanded" for c in cands):
            for h in list(cl["evidence"]):
                src = (registry.meta(h) or {}).get("from")
                if src and registry.has(src):
                    if src not in cl["evidence"]:
                        cl["evidence"].append(src)
                        added.append(src)
                else:
                    errors.append(f"claim {i} rests only on graph-linked evidence {h} without its endpoint")
                    break
    valid = set(registry.handles())
    inline = handles_in(f["answer"])
    stripped += [h for h in inline if h not in valid and h not in stripped]
    f["answer"] = strip_markers(f["answer"], valid)
    if not f["answer"] and f["claims"]:
        f["answer"] = " ".join(c["text"] for c in f["claims"] if c["text"])
    if not f["answer"]:
        errors.append("the answer is empty")
    if not f["claims"] and not f["insufficient_evidence"]:
        errors.append("no claims: cite evidence handles for every statement, or set insufficient_evidence")
    return GateResult(ok=not errors, final=f, errors=errors, stripped=stripped, added_endpoints=added)


# ---------------------------------------------------------------------------------------------- rendering
def render(final: dict, registry) -> tuple[str, list[dict], dict[str, int]]:
    """Gated final -> (answer markdown with [n] markers, citation dicts, {handle: n})."""
    order: list[str] = []
    basis_of: dict[str, str] = {}
    for h in handles_in(final["answer"]):
        if registry.has(h) and h not in order:
            order.append(h)
    for cl in final["claims"]:
        for h in cl["evidence"]:
            if registry.has(h):
                basis_of.setdefault(h, cl["basis"])
                if h not in order:
                    order.append(h)
    nmap = {h: i for i, h in enumerate(order, 1)}

    def to_n(text: str) -> str:
        def sub(m):
            return "".join(f"[{nmap[h]}]" for h in handles_in(m.group(0)) if h in nmap)
        return _MARKER.sub(sub, text or "").strip()

    text = to_n(final["answer"])
    if final["claims"] and not re.search(r"\[\d+\]", text):  # the prose has no markers: list the claims
        lines = [f"- {to_n(c['text'])} " + "".join(f"[{nmap[h]}]" for h in c["evidence"] if h in nmap)
                 for c in final["claims"]]
        text = (text + "\n\n" if text else "") + "\n".join(x.rstrip() for x in lines)
    if final.get("conflicts"):
        text += "\n\n**Conflicts in the evidence**\n" + "\n".join(f"- {to_n(x)}" for x in final["conflicts"])
    if final.get("unresolved"):
        text += "\n\n**Not resolved**\n" + "\n".join(f"- {to_n(x)}" for x in final["unresolved"])
    cites = [citation(registry.get(h), n, handle=h, basis=basis_of.get(h)) for h, n in nmap.items()]
    return text.strip(), cites, nmap


# ---------------------------------------------------------------------------------------------- fallback
def fallback_answer(question: str, intent: str, registry, client, *, instructions: str | None = None,
                    max_items: int = 8, max_chars: int = 900, graph_slots: int = 4) -> dict:
    """Deterministic answer over the registered evidence: answer.synthesize (else extractive) over
    answer.evidence_block. -> {answer, citations, mode, error}."""
    pairs = [(h, registry.get(h)) for h in registry.handles()]
    results = []
    by_id: dict[int, tuple[str, Any]] = {}
    for h, c in pairs:
        r = result_dict(c)
        results.append(r)
        by_id[id(r)] = (h, c)
    ev = ans.evidence_block(results, max_items, max_chars, graph_slots=graph_slots)
    by_n = {e["n"]: by_id[id(e["result"])] for e in ev}
    mode, err = "synthesize", None
    try:
        if not ev:
            raise RuntimeError("no evidence")
        if client is None:
            raise RuntimeError("no answer model")
        out = ans.synthesize(question, intent, ev, client, instructions=instructions)
        text, cites = out["answer"], out["citations"]
    except Exception as e:  # noqa: BLE001 - provider down / bad output: extractive
        err = f"{type(e).__name__}: {str(e)[:200]}"
        text, cites = ans.extractive(question, ev, min(5, len(ev)))
        mode = "extractive"
    enriched = []
    for ct in cites:
        h, c = by_n.get(ct.get("n"), (None, None))
        if c is not None:
            full = citation(c, ct["n"], handle=h, basis="text_states" if mode == "synthesize" else None)
            enriched.append({**full, **{k: v for k, v in ct.items() if v is not None}})
        else:
            enriched.append(ct)
    return {"answer": text, "citations": enriched, "mode": mode, "error": err}
