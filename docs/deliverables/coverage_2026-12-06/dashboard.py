"""Read-only acceptance dashboard (per domain + overall). Run with: uv run --no-sync python dashboard.py <scratch>/final"""
import json
import sys
from collections import Counter

from eidos.copilot import applicability as A
from eidos.copilot import answers
from eidos.ui_data.read import _rows

OUT = sys.argv[1]
WB = {"Instrumentation": ("1e1466ca-c5a8-444f-a25c-45b20f68f933", "instr"),
      "Civil": ("3d33dfdb-df6b-49d8-ad20-37a6413256fb", "civil"),
      "Electrical": ("a78112be-f3cf-4ed3-93fe-2f189352e04a", None),
      "Piping": ("4b204bb5-dfb2-452c-a275-33981f620615", "piping"),
      "Tank": ("31931d60-52ca-48bd-8c0c-0f4fd18c81ed", "tank")}
EXCLUDED_UNITLESS = {"Civil": 671, "Instrumentation": 10, "Electrical": 2, "Piping": 0, "Tank": 0}  # audit §4
ACCEPTED = ("supported", "calculated", "approved")

rows_out = []
for dom, (wb, ev) in WB.items():
    reqs = _rows("SELECT id, status, attributes FROM copilot_requirements WHERE workbook_id = :w", w=wb)
    cur = {str(r["requirement_id"]): r for r in _rows(
        """SELECT a.requirement_id, a.status, (a.value IS NOT NULL AND a.value::text <> 'null') AS has_value,
                  EXISTS (SELECT 1 FROM copilot_answer_evidence e WHERE e.answer_id = a.id
                          AND e.role IN ('support', 'calc_input') AND e.page_number IS NOT NULL) AS has_page
           FROM copilot_answers a JOIN copilot_requirements r ON r.id = a.requirement_id
           WHERE r.workbook_id = :w AND NOT a.superseded""", w=wb)}
    c = Counter()
    for r in reqs:
        app = (r["attributes"] or {}).get("_applicability") or {}
        act = app.get("action")
        if r["status"] == "skipped_existing" or act == "keep":
            c["existing_kept"] += 1
            continue
        if act == "not_applicable" or r["status"] == "not_applicable":
            c["not_applicable"] += 1
            continue
        c["eligible"] += 1
        probe = (r["attributes"] or {}).get("_evidence_probe") or {}
        if probe.get("state") == "candidate_source":
            c["probe_candidate"] += 1
        a = cur.get(str(r["id"]))
        if a is None:
            c["not_run"] += 1
            continue
        c["attempted"] += 1
        if a["has_value"]:
            c["filled"] += 1
            c["filled_with_page_evidence"] += bool(a["has_page"])
            if a["status"] in ACCEPTED:
                c["auto_accepted"] += 1
                c["auto_accepted_without_page_evidence"] += not a["has_page"]
            else:
                c["filled_review"] += 1
        c[f"status:{a['status']}"] += 1
    keyed = {}
    if ev:
        try:
            d = json.load(open(f"{OUT}/{ev}.json"))
            dm = next(iter((d.get("domains") or {}).values()), d) if isinstance(d.get("domains"), dict) else d
            m = dm.get("metrics", dm) if isinstance(dm, dict) else {}
            v = m.get("value") or {}
            keyed = {"key_value_cells": v.get("cells"), "exact": v.get("exact"), "within_tol": v.get("within_tolerance"),
                     "wrong": v.get("wrong"), "missed": v.get("missed"), "unsupported": m.get("unsupported_answers"),
                     "recall": v.get("recall"), "precision": v.get("precision")}
        except Exception as e:  # noqa: BLE001
            keyed = {"error": str(e)[:80]}
    rows_out.append({"domain": dom, "total": len(reqs), "excluded_unitless_rows": EXCLUDED_UNITLESS[dom], **c, **keyed})

print(json.dumps(rows_out, indent=1, default=str))
json.dump(rows_out, open(f"{OUT}/dashboard.json", "w"), indent=1, default=str)
