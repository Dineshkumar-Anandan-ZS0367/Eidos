"""Processed BOQ / MTO workbooks in chat (read-only over the Copilot's stored results; nothing is re-processed).

A spreadsheet dropped in a chat is matched to the Copilot workbook with the same content (sha256 of the bytes,
copilot_workbooks.sha256). When it matches, the chat gets that workbook's existing context: its rows
(copilot_requirements), current answers (copilot_answers), answer evidence (copilot_answer_evidence, the evidence
the Copilot retrieved through eidos.rag.retrieval_service.RetrievalService at fill time), cell provenance
(copilot_cell_provenance) and its evidence documents (evidence_version_ids: their pages, graph and vision index are
already processed). Several Copilot workbooks with the same bytes: the one with the most answers (then the newest)
is used, the others are reported. A file that matches nothing is NOT processed automatically: the user is told
to open it in the Copilot.

Chat link (no schema change): an assistant message with meta.answer_mode "workbook_link" and meta.workbook
{workbook_id, ...}; unlinking sets meta.unlinked. linked_workbooks(s, session_id) reads them back. A chat only ever
consults its own linked workbooks (no cross-chat context).

Row questions ("why was this BOQ item mapped to this drawing", "show the source drawing for row 12", "what evidence
supports the quantity in C6"): row_answer() resolves the row (cell address, row number, item code or the row's
description) inside the linked workbooks and answers from the stored answer, its frozen evidence (cell provenance,
provenance.diagnosis) and validation - the same evidence the workbook was filled from, no new retrieval."""

from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from typing import Any

from sqlalchemy import select, text

log = logging.getLogger(__name__)

SPREADSHEET_EXTENSIONS = (".xlsx", ".xlsm")
ROW_INTENT = "spreadsheet_row_evidence"
MAX_ROWS = 3
DRAWING_SOURCES = ("drawing_view", "page_image", "drawing", "vision_observation", "region")

_CELL = re.compile(r"\b(?:cell\s+)?([A-Z]{1,3})\s?(\d{1,6})\b")
_ROW = re.compile(r"\brow\s*(?:no\.?|number|#)?\s*(\d{1,6})\b", re.IGNORECASE)
_ITEM = re.compile(r"\b(?:item|s\.?\s?no\.?|sr\.?\s?no\.?|serial)\s*(?:no\.?|number|#)?\s*([0-9][0-9A-Za-z.\-/]*)",
                   re.IGNORECASE)
_QUOTED = re.compile(r"[\"“']([^\"”'\n]{3,120})[\"”']")
# the question is about the workbook's rows (and not a general document question)
_ROW_CUES = re.compile(r"\b(row|rows|item|items|line item|cell|boq|mto|bill of quantit|quantity|qty|this entry|"
                       r"workbook|spreadsheet|excel|filled|mapped|mapping)\b", re.IGNORECASE)
_WHY = re.compile(r"\b(why|reason|mapped|mapping|how (?:was|did)|explain)\b", re.IGNORECASE)
_SOURCE = re.compile(r"\b(source (?:drawing|page|document)|show (?:me )?(?:the )?(?:source|drawing|page)|"
                     r"which drawing|where .* (?:from|found))\b", re.IGNORECASE)
_EVIDENCE = re.compile(r"\b(evidence|support|supports|supported|based on|proof|prove|backs?)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------------------------- matching
def is_spreadsheet(filename: str | None) -> bool:
    return str(filename or "").lower().endswith(SPREADSHEET_EXTENSIONS)


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rows(sql: str, **kw) -> list[dict]:
    from eidos.ui_data.read import _rows as rows

    return rows(sql, **kw)


def match_workbooks(sha256: str) -> list[dict]:
    """Copilot workbooks with these exact bytes, most complete first (answers, then newest)."""
    return _rows("""
        SELECT w.id::text AS workbook_id, w.filename, w.status, w.created_at,
               (SELECT count(*) FROM copilot_requirements q WHERE q.workbook_id = w.id) AS n_rows,
               (SELECT count(*) FROM copilot_answers a JOIN copilot_requirements q ON q.id = a.requirement_id
                WHERE q.workbook_id = w.id AND NOT a.superseded) AS n_answers
        FROM copilot_workbooks w WHERE w.sha256 = :sha
        ORDER BY n_answers DESC, w.created_at DESC""", sha=str(sha256).lower())


def workbook_context(workbook_id: str) -> dict | None:
    """What the chat can use from a processed workbook (counts, evidence documents, missing / stale artifacts)."""
    wb = _rows("""SELECT id::text AS workbook_id, filename, sha256, status, sheets, evidence_version_ids, created_at,
                         updated_at, project_id::text AS project_id FROM copilot_workbooks WHERE id::text = :w""",
               w=str(workbook_id))
    if not wb:
        return None
    w = wb[0]
    counts = _rows("""
        SELECT (SELECT count(*) FROM copilot_requirements q WHERE q.workbook_id = :w) AS rows,
               (SELECT count(*) FROM copilot_answers a JOIN copilot_requirements q ON q.id = a.requirement_id
                WHERE q.workbook_id = :w AND NOT a.superseded) AS answers,
               (SELECT count(*) FROM copilot_answer_evidence e JOIN copilot_answers a ON a.id = e.answer_id
                JOIN copilot_requirements q ON q.id = a.requirement_id
                WHERE q.workbook_id = :w AND NOT a.superseded) AS evidence,
               (SELECT count(*) FROM copilot_cell_provenance c WHERE c.workbook_id = :w) AS provenance_cells,
               (SELECT max(a.created_at) FROM copilot_answers a JOIN copilot_requirements q
                ON q.id = a.requirement_id WHERE q.workbook_id = :w) AS last_fill,
               (SELECT count(*) FROM copilot_workbook_profiles p WHERE p.workbook_id = :w AND p.kind = 'approved'
                AND p.status = 'approved') AS approved_profiles""", w=w["workbook_id"])[0]
    by_status = {r["status"]: int(r["n"]) for r in _rows("""
        SELECT a.status, count(*) AS n FROM copilot_answers a JOIN copilot_requirements q ON q.id = a.requirement_id
        WHERE q.workbook_id = :w AND NOT a.superseded GROUP BY a.status""", w=w["workbook_id"])}
    vids = [str(v) for v in (w.get("evidence_version_ids") or []) if v]
    docs = _rows("""SELECT v.id::text AS version_id, d.filename, v.status, v.frozen_at FROM document_versions v
                    JOIN documents d ON d.id = v.document_id WHERE v.id::text = ANY(:v)""", v=vids) if vids else []
    from eidos.api.routers.projects import is_processed  # the chat scope's notion of a processed document

    missing: list[str] = []
    if not int(counts["rows"] or 0):
        missing.append("the Copilot has not read the workbook's rows yet")
    if not int(counts["answers"] or 0):
        missing.append(f"the Copilot has not filled this workbook yet (status {w['status']}): no stored answers or "
                       "evidence")
    if not vids:
        missing.append("no evidence documents are recorded for this workbook")
    known = {d["version_id"] for d in docs}
    for v in vids:
        if v not in known:
            missing.append(f"evidence document {v} no longer exists")
    stale = []
    for d in docs:
        if not is_processed(d["status"]):
            missing.append(f"evidence document {d['filename']} is not processed (status {d['status']})")
        if counts["last_fill"] and d.get("frozen_at") and d["frozen_at"] > counts["last_fill"]:
            stale.append(f"{d['filename']} was re-processed after the workbook was filled; its answers may be stale")
    return {"workbook_id": w["workbook_id"], "filename": w["filename"], "sha256": w["sha256"], "status": w["status"],
            "sheets": [s.get("name") for s in (w.get("sheets") or []) if isinstance(s, dict)],
            "rows": int(counts["rows"] or 0), "answers": int(counts["answers"] or 0),
            "evidence": int(counts["evidence"] or 0), "provenance_cells": int(counts["provenance_cells"] or 0),
            "answers_by_status": by_status, "schema_approved": bool(int(counts["approved_profiles"] or 0)),
            "evidence_documents": [{"version_id": d["version_id"], "filename": d["filename"], "status": d["status"],
                                    "processed": is_processed(d["status"])} for d in docs],
            "evidence_version_ids": vids, "missing": missing, "stale": stale,
            "last_fill": counts["last_fill"].isoformat() if counts["last_fill"] else None, "reprocessed": False}


def resolve_upload(filename: str, data: bytes) -> dict:
    """{filename, sha256, matched, workbook (context) | None, also: other workbooks with the same bytes, reason}."""
    sha = sha256_of(data)
    out: dict = {"filename": filename, "sha256": sha, "matched": False, "workbook": None, "also": [], "reason": None}
    if not is_spreadsheet(filename):
        out["reason"] = "not a spreadsheet (.xlsx / .xlsm)"
        return out
    hits = match_workbooks(sha)
    if not hits:
        out["reason"] = ("no BOQ Copilot workbook has this exact file; it was not processed automatically - open it "
                         "in the BOQ Copilot to process it")
        return out
    out["matched"] = True
    out["workbook"] = workbook_context(hits[0]["workbook_id"])
    out["also"] = [{"workbook_id": h["workbook_id"], "status": h["status"], "answers": int(h["n_answers"] or 0)}
                   for h in hits[1:]]
    return out


# ---------------------------------------------------------------------------------------------- chat link
def linked_workbooks(s, session_id) -> list[str]:
    """Workbook ids linked to a chat (workbook_link messages not unlinked), oldest first, unique."""
    rows = s.execute(text("""
        SELECT meta->'workbook'->>'workbook_id' FROM chat_messages
        WHERE session_id = :s AND role = 'assistant' AND meta->>'answer_mode' = 'workbook_link'
          AND coalesce(meta->>'unlinked', 'false') <> 'true' ORDER BY created_at"""), {"s": str(session_id)}).all()
    return list(dict.fromkeys(r[0] for r in rows if r[0]))


def link_message(res: dict) -> tuple[str, dict]:
    """(content, meta) of the assistant message that links a recognised workbook to the chat."""
    wb = res["workbook"]
    st = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(wb["answers_by_status"].items())) or "none"
    docs = ", ".join(f"{d['filename']} ({d['status']})" for d in wb["evidence_documents"]) or "none recorded"
    lines = [(f"I recognised **{wb['filename']}**: it was already processed by the BOQ Copilot (workbook status "
             f"{wb['status']}). Nothing was re-processed; I will use its stored results."),
             (f"- Rows: {wb['rows']} · current answers: {wb['answers']} ({st}) · evidence records: {wb['evidence']} · "
             f"cells with provenance: {wb['provenance_cells']}"),
             f"- Evidence documents: {docs}"]
    if wb["missing"]:
        lines.append("- Not available: " + "; ".join(wb["missing"]))
    if wb["stale"]:
        lines.append("- Possibly stale: " + "; ".join(wb["stale"]))
    if res.get("also"):
        lines.append(f"- The same file was also uploaded to the Copilot as {len(res['also'])} other workbook(s); "
                     "the one with the most answers is used.")
    if wb["answers"]:
        lines.append("Ask about a row, for example: “why was row 6 mapped to this drawing?”, “show the source "
                     "drawing for cell C6”, “what evidence supports the quantity in row 6?”.")
    meta = {"answer_mode": "workbook_link", "intent": "upload", "uncertain": [],
            "workbook": {k: wb[k] for k in ("workbook_id", "filename", "sha256", "status", "rows", "answers",
                                            "evidence", "evidence_version_ids", "missing", "stale")},
            "workbook_also": res.get("also") or []}
    return "\n".join(lines), meta


def unmatched_message(res: dict) -> str:
    return (f"**{res['filename']}** is not a workbook the BOQ Copilot has processed (no workbook with the same "
            f"content). It was not processed automatically: open it in the BOQ Copilot to process it, then attach it "
            "here again.")


# ---------------------------------------------------------------------------------------------- row questions
def _requirements(s, workbook_ids: list[str]) -> list:
    from eidos.db.models import EngineeringRequirement

    ids = [uuid.UUID(str(w)) for w in workbook_ids]
    return list(s.scalars(select(EngineeringRequirement).where(EngineeringRequirement.workbook_id.in_(ids))))


def _terms(t: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", str(t or "").lower()) if len(w) >= 3} - {
        "the", "and", "for", "this", "that", "row", "item", "why", "was", "were", "what", "which", "show", "source",
        "drawing", "evidence", "supports", "support", "quantity", "mapped", "boq", "mto", "cell", "value", "from",
        "with", "how", "did", "copilot", "workbook", "sheet", "line", "entry", "filled", "page", "document"}


def find_rows(question: str, reqs: list) -> tuple[list, str]:
    """Rows a question refers to -> (requirements, how). Cell address > row number > item code > description."""
    q = question or ""
    low = " ".join(q.lower().split())
    names = sorted({r.sheet_name for r in reqs if r.sheet_name}, key=len, reverse=True)
    sheet = next((n for n in names if " ".join(n.lower().split()) in low), None)  # a sheet named in the question
    in_sheet = [r for r in reqs if sheet is None or r.sheet_name == sheet]
    cells = {f"{a}{n}" for a, n in _CELL.findall(q) if a.upper() == a}
    if cells:
        hit = [r for r in in_sheet if str((r.target or {}).get("cell") or "").upper() in cells]
        if hit:
            return hit, "cell"
    m = _ROW.search(q)
    if m:
        hit = [r for r in in_sheet if int(r.source_row or 0) == int(m.group(1))]
        if hit:
            return hit, "row"
    m = _ITEM.search(q)
    if m:
        code = m.group(1).strip(". ").lower()
        hit = [r for r in in_sheet if str(r.item_code or "").strip().lower() == code]
        if hit:
            return hit, "item"
    wanted = set()
    for qm in _QUOTED.finditer(q):
        wanted |= _terms(qm.group(1))
    wanted = wanted or _terms(q)
    if len(wanted) >= 2:
        scored = []
        for r in in_sheet:
            dt = _terms(r.description_raw)
            ov = len(wanted & dt)
            if ov >= max(2, int(0.6 * len(wanted) + 0.5)):
                scored.append((ov, -len(dt), r))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        if scored:
            best = scored[0][0]
            return [r for ov, _n, r in scored if ov == best], "description"
    return [], ""


def _kind(question: str) -> str:
    if _SOURCE.search(question):
        return "source_drawing"
    if _WHY.search(question):
        return "why_mapped"
    if _EVIDENCE.search(question):
        return "evidence"
    return "explain"


def _fmt_value(v: Any) -> str:
    if isinstance(v, dict):
        val, unit = v.get("value"), v.get("unit")
        return "no value" if val is None else f"{val}{(' ' + unit) if unit else ''}"
    return "no value" if v is None else str(v)


def _row_detail(s, req) -> dict:
    """The stored answer of one row: provenance.diagnosis when the cell has provenance, else the answer + evidence."""
    from eidos.copilot import answers as A
    from eidos.copilot import provenance as P
    from eidos.db.models import AnswerEvidence, EngineeringAnswer

    cell = (req.target or {}).get("cell")
    if cell and P.get_row(s, req.workbook_id, req.sheet_name, cell) is not None:
        try:
            d = P.diagnosis(str(req.workbook_id), req.sheet_name, cell)
            return {"source": "cell_provenance", **d}
        except Exception as e:  # noqa: BLE001 - not filled / no provenance: the answer row below
            log.debug("no provenance for %s!%s: %s", req.sheet_name, cell, e)
    a = s.scalar(select(EngineeringAnswer).where(EngineeringAnswer.requirement_id == req.id,
                                                 EngineeringAnswer.superseded.is_(False))
                 .order_by(EngineeringAnswer.created_at.desc()).limit(1))
    if a is None:
        return {"source": "none", "status": req.status, "evidence": [], "value": None}
    ev = list(s.scalars(select(AnswerEvidence).where(AnswerEvidence.answer_id == a.id)))
    out = A.answer_out(a, req, ev)
    cards = [{"evidence_id": e["id"], "role": e["role"], "page_id": e["page_id"], "page_number": e["page_number"],
              "document": {"doc_number": e["doc_number"], "version_id": e["document_version_id"]},
              "bbox": e["bbox"], "source_type": e["source_type"], "excerpt": (e["source_text"] or "")[:600],
              "retrieval_method": e["retrieval_method"], "page_url": e["image_url"], "crop_url": e["crop_url"],
              "region_id": e["region_id"]} for e in out.get("evidence") or []]
    return {"source": "answer", "value": out["effective_value"], "status": out["status"],
            "fill_method": out["basis"], "confidence": out["confidence"], "reasoning": out["reasoning"],
            "evidence": [c for c in cards if c["role"] != "rejected"],
            "rejected_evidence": [c for c in cards if c["role"] == "rejected"],
            "validation": {"checks": out["validation"], "issues": []}, "calculation": out["calculation"]}


def _citation(card: dict, n: int, req) -> dict:
    doc = card.get("document") or {}
    st = str(card.get("source_type") or "text")
    return {"n": n, "page_id": card.get("page_id"), "page_number": card.get("page_number"),
            "document_version_id": doc.get("version_id"), "bbox": card.get("bbox"),
            "region_id": card.get("region_id"), "section": doc.get("doc_number") or doc.get("title")
            or doc.get("filename") or "Copilot evidence", "printed_label": card.get("printed_label"),
            "object_type": st, "snippet": (card.get("excerpt") or "")[:400],
            "evidence_kind": "page_image" if st in DRAWING_SOURCES else ("table_row" if "table" in st else st),
            "basis": "drawing_shows" if st in DRAWING_SOURCES else "text_states", "status": "copilot_evidence",
            "channels": {str(card.get("retrieval_method") or "copilot"): {}},
            "image_url": card.get("crop_url") or card.get("page_url"), "uncertain": False}


def row_answer(question: str, workbook_ids: list[str], *, previous: list[str] | None = None) -> dict | None:
    """ask()-shaped answer for a question about rows of the chat's linked workbooks, else None."""
    if not workbook_ids or not _ROW_CUES.search(question or ""):
        return None
    t0 = time.perf_counter()
    from eidos.db.session import session_scope

    with session_scope() as s:
        reqs = _requirements(s, workbook_ids)
        found, how = find_rows(question, reqs)
        if not found and previous:  # "what evidence supports this quantity?" after a question about a row
            found, how = find_rows(previous[-1], reqs)
            how = f"{how} (from the previous question)" if found else how
        if not found:
            return None
        kind = _kind(question)
        found = sorted(found, key=lambda r: (r.sheet_name, r.source_row))
        lines: list[str] = []
        cites: list[dict] = []
        drawing_pages: list[dict] = []
        if len(found) > MAX_ROWS:
            lines.append(f"{len(found)} rows match; the first {MAX_ROWS} are shown. Name the sheet and row or cell "
                         "to pick one.")
        wbs = {r["workbook_id"]: r["filename"] for r in _rows(
            "SELECT id::text AS workbook_id, filename FROM copilot_workbooks WHERE id::text = ANY(:w)",
            w=[str(w) for w in workbook_ids])}
        for req in found[:MAX_ROWS]:
            d = _row_detail(s, req)
            cell = (req.target or {}).get("cell")
            desc = " ".join((req.description_raw or "").split())[:160]
            head = (f"**{wbs.get(str(req.workbook_id), 'Workbook')} · sheet “{req.sheet_name}” · row {req.source_row}"
                    + (f" · cell {cell}" if cell else "") + f"**: {desc}")
            lines.append(head)
            if d["source"] == "none":
                lines.append(f"The Copilot has no stored answer for this row (row status {req.status}). Nothing was "
                             "re-run.")
                continue
            val = _fmt_value(d.get("value"))
            method = d.get("fill_method_label") or d.get("fill_method") or "-"
            conf = d.get("confidence")
            lines.append(f"Value: {val} · status {d.get('status_label') or d.get('status')} · method {method}"
                         + (f" · confidence {conf:.2f}" if isinstance(conf, (int, float)) else "")
                         + " (stored by the Copilot; source facts below).")
            ev = d.get("evidence") or []
            first = len(cites) + 1
            for card in ev[:6]:
                c = _citation(card, len(cites) + 1, req)
                cites.append(c)
                if c["page_id"] and c["evidence_kind"] == "page_image" and kind in ("source_drawing", "why_mapped"):
                    drawing_pages.append(c)
            if ev:
                refs = "".join(f"[{i}]" for i in range(first, len(cites) + 1))
                docs = sorted({f"{(c.get('section') or '')} p.{c['page_number']}" for c in cites[first - 1:]
                               if c.get("page_number")})
                lines.append(f"Evidence the Copilot used {refs}: " + "; ".join(docs) + ".")
            else:
                lines.append("No usable evidence is stored for this row" +
                             (" (the Copilot did not find a value)." if d.get("status") == "not_found" else "."))
            if kind in ("why_mapped", "explain") and d.get("reasoning"):
                lines.append(f"Copilot's reasoning at fill time (interpretation, not a source fact): "
                             f"{' '.join(str(d['reasoning']).split())[:600]}")
            calc = d.get("calculation")
            if calc and isinstance(calc, dict) and (calc.get("expression") or calc.get("formula")):
                lines.append(f"Calculation: {calc.get('expression') or calc.get('formula')}")
            checks = ((d.get("validation") or {}).get("checks") or {})
            failed = [k for k, v in checks.items() if v == "failed"]
            if failed:
                lines.append("Validation checks that failed: " + ", ".join(failed) + ".")
            rej = d.get("rejected_evidence") or []
            if rej and kind in ("why_mapped", "evidence"):
                lines.append(f"{len(rej)} candidate source(s) were rejected by the Copilot's checks.")
            if kind == "source_drawing" and not any(c["evidence_kind"] == "page_image" for c in cites[first - 1:]):
                pages = sorted({c["page_number"] for c in cites[first - 1:] if c.get("page_number")})
                lines.append("None of this row's evidence is a drawing view or page image" +
                             (f"; its sources are text/table evidence on p.{', p.'.join(map(str, pages))}."
                              if pages else "."))
    drawing = None
    if drawing_pages:
        from eidos.api.common import image_url

        drawing = {"request_id": str(uuid.uuid4()), "status": "verified", "entity": found[0].description_raw[:80],
                   "evidence_type": "copilot_evidence",
                   "pages": [{"n": c["n"], "page_id": c["page_id"], "page_number": c["page_number"],
                              "version_id": c["document_version_id"], "image_url": image_url(c["page_id"]),
                              "title": c.get("section"), "level": "copilot_evidence"}
                             for c in {c["page_id"]: c for c in drawing_pages}.values()][:4]}
    rec = {"intent": ROW_INTENT, "kind": kind, "matched_by": how, "workbook_ids": [str(w) for w in workbook_ids],
           "rows": [{"workbook_id": str(r.workbook_id), "sheet": r.sheet_name, "row": r.source_row,
                     "requirement_id": str(r.id)} for r in found[:MAX_ROWS]], "citations": len(cites),
           "ms": round((time.perf_counter() - t0) * 1000, 1)}
    log.info("workbook_row %s", rec)
    return {"question": question, "intent": ROW_INTENT, "answer": "\n\n".join(lines), "answer_mode": "workbook_row",
            "citations": cites, "plan": {"engine": "copilot_evidence", "workbook_row": rec,
                                         **({"drawing_ui": drawing} if drawing else {})},
            "latency_ms": int((time.perf_counter() - t0) * 1000), "uncertain": []}


__all__ = ["ROW_INTENT", "SPREADSHEET_EXTENSIONS", "find_rows", "is_spreadsheet", "link_message", "linked_workbooks",
           "match_workbooks", "resolve_upload", "row_answer", "sha256_of", "unmatched_message", "workbook_context"]
