"""Answer generation: LLM synthesis with numbered citations (DB prompt "answer_synthesis") or extractive.

Every evidence item / citation carries its location: document or section path, physical page (pack page),
printed page label, drawing view label and bbox. Evidence reached only through a candidate / ambiguous graph
link is marked UNCERTAIN in the prompt, the extractive answer and the citation (uncertain: true)."""

from __future__ import annotations

import logging
import re

from eidos.index.text import truncate
from eidos.registry import get_prompt

log = logging.getLogger(__name__)


def _view_label(r: dict) -> str | None:
    v = r.get("view") or {}
    return v.get("label") or None


def _loc(r: dict) -> str:
    """'B224-...-34213 > Sheet 2 details, p.102 (printed "Sheet 2 of 3"), view SECTION A-A'."""
    node = r.get("toc_node") or {}
    bits = []
    if r.get("section"):
        bits.append(truncate(r["section"], 120))
    elif node.get("doc_number"):
        bits.append(node["doc_number"])
    elif node.get("title"):
        bits.append(truncate(node["title"], 60))
    page = ""
    if r.get("pack_page_number"):
        page = f"p.{r['pack_page_number']}"
    elif r.get("page_number"):
        page = f"page {r['page_number']}"
    if page and r.get("printed_label"):
        page += f" (printed \"{r['printed_label']}\")"
    if page:
        bits.append(page)
    if _view_label(r):
        bits.append(f"view {_view_label(r)}")
    return ", ".join(bits)


def evidence_block(results: list[dict], max_items: int, max_chars: int, graph_slots: int = 0) -> list[dict]:
    """The first max_items direct hits plus up to graph_slots linked (graph-expanded) items, numbered 1..n."""
    direct = [r for r in results if not r.get("graph")][:max_items]
    linked = [r for r in results if r.get("graph")][: max(0, graph_slots)]
    picked = set(map(id, direct + linked))
    out = []
    for r in results:  # keep the result order
        if id(r) not in picked:
            continue
        out.append({"n": len(out) + 1, "result": r, "text": truncate(r.get("text") or "", max_chars),
                    "loc": _loc(r), "uncertain": bool(r.get("uncertain"))})
    return out


def _citation(e: dict) -> dict:
    r = e["result"]
    ev = r.get("evidence") or {}
    view = r.get("view") or {}
    return {"n": e["n"], "object_id": r.get("object_id"), "object_type": r.get("object_type"),
            "entity_id": r.get("entity_id"), "table_row_id": r.get("table_row_id"),
            "page_id": ev.get("page_id"), "page_number": r.get("page_number"),
            "pack_page_number": r.get("pack_page_number"), "printed_label": r.get("printed_label"),
            "section": r.get("section"), "section_path": r.get("section_path") or [],
            "view_label": view.get("label"), "view": view or None,
            "region": ev.get("region"), "bbox": r.get("bbox"), "toc_node": r.get("toc_node"), "location": e["loc"],
            "uncertain": bool(e.get("uncertain")), "via": (r.get("graph") or {}).get("via"),
            "snippet": truncate(e["text"], 300)}


def extractive(question: str, ev: list[dict], n: int) -> tuple[str, list[dict]]:
    if not ev:
        return ("No evidence was found for this question in the indexed documents. Check that the documents "
                "are processed (index stage) or rephrase with a document number, tag or title."), []
    used = ev[:n]
    lines = ["Most relevant evidence (no generated answer):"]
    for e in used:
        flag = " [uncertain link]" if e.get("uncertain") else ""
        lines.append(f"[{e['n']}]{flag} {truncate(e['text'], 300)} ({e['loc']})" if e["loc"]
                     else f"[{e['n']}]{flag} {truncate(e['text'], 300)}")
    return "\n".join(lines), [_citation(e) for e in used]


def synthesize(question: str, intent: str, ev: list[dict], client, instructions: str | None = None) -> dict:
    """Returns {answer, citations, insufficient_evidence, invalid_citations, prompt_version}. Raises on provider
    failure (caller falls back to extractive). instructions: the project's custom instructions (prompt variable
    project_instructions, used by answer_synthesis v3; "none" when absent)."""
    blocks = "\n\n".join(
        f"[{e['n']}]{' UNCERTAIN' if e.get('uncertain') else ''} ({e['loc']}; {e['result'].get('object_type')}"
        + (f"; linked via {' -> '.join(h['rel_type'] for h in (e['result'].get('graph') or {}).get('via') or [])}"
           if e["result"].get("graph") else "") + f")\n{e['text']}" for e in ev)
    p = get_prompt("answer_synthesis", {"question": question, "intent": intent, "evidence": blocks,
                                        "n_evidence": len(ev), "n_uncertain": sum(1 for e in ev if e.get("uncertain")),
                                        "project_instructions": (instructions or "").strip() or "none"})
    if p is None:
        raise RuntimeError("prompt 'answer_synthesis' is not configured")
    res = client.chat([{"role": "system", "content": p.system_prompt}, {"role": "user", "content": p.user_prompt}],
                      json_schema=p.output_schema or None, schema_name="answer_synthesis")
    d = res.parsed if isinstance(res.parsed, dict) else {}
    answer = str(d.get("answer") or res.content or "").strip()
    if not answer:
        raise RuntimeError("empty answer from LLM")
    cited = set()
    for x in d.get("citations") or []:
        try:
            cited.add(int(x))
        except (TypeError, ValueError):
            pass
    cited |= {int(m) for m in re.findall(r"\[(\d+)\]", answer)}
    valid = {e["n"] for e in ev}
    invalid = sorted(cited - valid)
    for bad in invalid:  # never show a citation that points to nothing
        answer = answer.replace(f"[{bad}]", "")
    used = [e for e in ev if e["n"] in cited]
    return {"answer": answer, "citations": [_citation(e) for e in used],
            "uncertain_citations": sorted(e["n"] for e in used if e.get("uncertain")),
            "insufficient_evidence": bool(d.get("insufficient_evidence")) or not ev,
            "invalid_citations": invalid, "uncited": not used,
            "prompt": {"template_id": p.template_id, "version": p.version, "hash": p.rendered_hash},
            "model": res.model, "latency_s": res.latency_s}


def validate_citations_llm(answer: str, ev: list[dict], client) -> dict:
    blocks = "\n\n".join(f"[{e['n']}] {e['text']}" for e in ev)
    p = get_prompt("citation_validation", {"answer": answer, "evidence": blocks})
    if p is None:
        return {}
    res = client.chat([{"role": "system", "content": p.system_prompt}, {"role": "user", "content": p.user_prompt}],
                      json_schema=p.output_schema or None, schema_name="citation_validation")
    return res.parsed if isinstance(res.parsed, dict) else {}
