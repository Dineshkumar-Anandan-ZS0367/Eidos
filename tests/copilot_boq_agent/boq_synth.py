"""Synthetic helpers for tests/copilot_boq_agent: an electrical BOQ workbook reproducing the structures of the real
Afcons sheet (header band rows 5-7 with merged group headers, section labels, parent descriptions, label rows, the
"12..51" serial typo, "Weight" units, inverted LED label rows, a unit-less item), a scripted chat client, synthetic
evidence and a fake retriever."""

from __future__ import annotations

import io
import json
import uuid

# (serial, description, unit) from sheet row 8 down; tests find rows with row_of(serial or description prefix)
_DATA: list[tuple[str | None, str, str | None]] = [
    (None, "LCS", None),
    ("1", "Supply of following type of Industrial / Flameproof local control stations as per specification", None),
    ("1.1", "Local control stations with start - stop push button, Local / Off / Remote selector switch", None),
    ("A", "Type -E2 (LCS for HT Motor) - Flame proof Ex (d) local control station", "No"),
    ("B", "Type -E2 (LCS for LT Motor) - Flame proof Ex (d) local control station", "No"),
    (None, "Earthing", None),
    ("2", "Supply of earth pit along with earth electrode shall be of 65mm dia. GI pipe", None),
    ("2.1", "Maintenance free chemical earth pit", "No"),
    ("2.2", "25 X 3 mm earth strip (For Lightning)", "Mtr"),
    (None, "HV POWER CABLE", None),
    ("3", "Supply of XLPE insulated, Aluminium conductor (Stranded and compacted) HV power cables", None),
    ("3.1", "1C X 630 sq.mm., 33 kV (E), A2XFY ", "Mtrs."),
    (None, "LV POWER CABLE", None),
    ("5", "Supply, of heavy duty type, 650 / 1100 V grade with Stranded Conductor LV power cables", None),
    ("5.1", "3.5C x 300 Sq.mm. , A2XFY ", "Mtrs."),
    ("5.2", "3C x 240 Sq.mm. , A2XFY", "Mtrs."),
    ("6", "Supply of Cable Glands, Single Compression type (Indoor), Nickel Plated brass", None),
    ("6.1", "M20×1.5 - Suitable for 2.5 sq.mm & 4 sq.mm. ", "Nos."),
    ("10", "Supply of Trefoil clamps for HT Cables ", "Nos."),
    ("10.1", "Industrial Trefoil clamps suitable for 1C X 630 sq.mm., 33 kV (UE), A2XFY", "Nos."),
    (None, "FIRE BLOCKS ", None),
    ("11", "Filling up of electrical and instrumentation cable cut outs with fire proof compound", "Cum"),
    ("12", "CABLE TRAYS", None),
    (None, "Supply of Cable Trays:\nLadder type Cable Trays & accessories shall be hot dip galvanised", None),
    ("12.1", "300(W) x 100(H) x 3(L) Ladder", "Mtrs."),
    (None, "ACCESSORIES", None),
    ("12.9", "HORIZONTAL BEND (90°) of Hot Dip Galvanized sheet steel material", None),
    ("12.10", "300 mm HORIZONTAL BEND(Perforated)", "Nos."),
    (None, "Supply of Cable Tray Cover :\nCover of Ladder type Cable Trays & accessories", None),
    ("12..51", "450(W) x 100(H) x 3(L) Ladder", "Mtrs."),
    (None, "CABLE TRAY SUPPORT AND ACCESSORIES ", None),
    ("12.52", "ISMC 75", " Weight "),
    (None, "STREET LIGHTING POLES", None),
    ("13", "Street light poles shall be of GI Pipe medium grade, steel tubular poles 9 m height", "Nos."),
    ("13.1", "LED-3: ", None),
    (None, "Surface mounted / Pendant Type Integral LED Tube Lights for industrial use", "Nos."),
    ("14", "Supply of junction box, flameproof, Ex d IIB, with terminals", "Nos."),
    ("23", "Supply of first aid wooden box with front door having clear glass & first aid items", None),
    ("24", "Supply of hand gloves of the following voltage grades conforming to IS 4770", None),
    ("24.1", "33000 Volts", "Nos."),
    ("24.2", "415 Volts ", "Nos."),
]

FIRST_ROW = 8
ROWS: list[tuple[int, str | None, str, str | None]] = [(FIRST_ROW + i, *r) for i, r in enumerate(_DATA)]


def row_of(key: str) -> int:
    """Sheet row of a serial ("12..51") or of the first description starting with `key`."""
    for r, serial, desc, _u in ROWS:
        if serial == key:
            return r
    for r, _s, desc, _u in ROWS:
        if desc.strip().upper().startswith(key.strip().upper()):
            return r
    raise KeyError(key)


def electrical_boq(salt: str | None = None) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws["A1"], ws["B1"] = "Client", "CRUDE OIL TERMINAL (COT), EPCC PACKAGE" + (f" {salt}" if salt else "")
    ws["A3"], ws["B3"] = "EPC", "Electrical Bill of Material-  BOQ_MTO"
    ws.merge_cells("A1:A2"), ws.merge_cells("B1:H2"), ws.merge_cells("A3:A4"), ws.merge_cells("B3:H4")
    for c, t in {"A5": "Sr No", "B5": "DESCRIPTION ", "C5": "UNIT ", "D5": "Qty", "E5": "SCOPE OF SUPPLY",
                 "G5": "PRICES ( IN INR)", "G6": "SUPPLY", "G7": "UNIT RATE", "H7": "UNIT RATE IN WORDS",
                 "I7": "TOTAL AMOUNT", "J5": "CONTINGENCY", "K5": "REMARKS"}.items():
        ws[c] = t
    for rng in ("A5:A7", "B5:B7", "C5:C7", "D5:D7", "E5:F6", "G5:I5", "G6:I6", "J5:J7", "K5:K7"):
        ws.merge_cells(rng)
    for r, serial, desc, unit in ROWS:
        if serial is not None:
            ws.cell(r, 1, serial)
        ws.cell(r, 2, desc)
        if unit is not None:
            ws.cell(r, 3, unit)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------------------------- fake chat
class FakeChat:
    """Scripted chat client routed by schema name: replies[schema_name] is a dict, a list (consumed in order) or a
    callable (messages) -> dict. Records every call."""

    model_name = "fake-boq-llm"

    def __init__(self, **replies):
        self.replies = replies
        self.calls: list[dict] = []

    def chat(self, messages, *, json_schema=None, schema_name="output", **kw):
        from eidos.providers.openai_compat import ChatResult

        self.calls.append({"schema_name": schema_name, "messages": messages})
        r = self.replies.get(schema_name)
        if isinstance(r, list):
            r = r.pop(0) if r else None
        if callable(r):
            r = r(messages)
        if r is None:
            raise RuntimeError(f"no scripted reply for {schema_name}")
        return ChatResult(json.dumps(r), r, {"usage": {"prompt_tokens": 100, "completion_tokens": 20}},
                          self.model_name, 0.01, 1)

    def count(self, schema_name: str) -> int:
        return sum(1 for c in self.calls if c["schema_name"] == schema_name)

    def user(self, i: int = -1) -> str:
        return self.calls[i]["messages"][1]["content"]


# ---------------------------------------------------------------------------------------------- evidence
VERSION = str(uuid.UUID(int=7))


def ev(text: str, *, ref: str | None = None, page: int = 1, value=None, unit=None, source_type="table_row",
       version: str = VERSION, doc: str = "EL-CS-001", score: float = 0.8, method: str = "lexical") -> dict:
    """An EvidenceItem dict (what retrieval returns), optionally with an extracted value."""
    extracted = {"value": value, "unit": unit} if value is not None else {}
    return {"ref_kind": "table_row", "ref_id": ref or str(uuid.uuid5(uuid.NAMESPACE_OID, text + str(page))),
            "document_version_id": version, "doc_number": doc, "revision": "R0", "page_id": f"p{page}",
            "page_number": page, "region_id": None, "bbox": None, "source_type": source_type, "source_text": text,
            "retrieval_method": method, "score": score, "extracted": extracted}


def worker_result(worker: str, hits: list[tuple[str, dict]], *, scope: str = "item", commercial: bool = False,
                  round_no: int = 0) -> dict:
    """A workers.run_worker-shaped result: hits = [(query_id, evidence dict)]."""
    return {"worker": worker, "round": round_no, "skipped": None, "runs": [],
            "queries": list(dict.fromkeys(q for q, _ in hits)),
            "items": [{"query_id": q, "worker": worker, "rank": i + 1, "commercial": commercial, "scope": scope,
                       "item": e} for i, (q, e) in enumerate(hits)]}


class FakeRetriever:
    """graph.OVERRIDES["retrieve"]-compatible: returns evidence whose text shares words with the query text."""

    def __init__(self, corpus: list[dict]):
        self.corpus = corpus
        self.calls: list[str] = []

    def __call__(self, req, plan, version_ids=None, **kw):
        from eidos.copilot.contracts import EvidenceItem

        q = str(getattr(plan, "normalized_description", "") or "")
        self.calls.append(q)
        words = {w for w in q.upper().replace(",", " ").split() if len(w) >= 4}
        vids = {str(v) for v in version_ids or []}
        out = []
        for e in self.corpus:
            if vids and str(e.get("document_version_id")) not in vids:
                continue
            hits = sum(1 for w in words if w in (e.get("source_text") or "").upper())
            if hits:
                out.append(EvidenceItem(**{**e, "score": min(1.0, 0.2 * hits)}))
        return out


COM_VERSION = str(uuid.UUID(int=9))


def fake_adjudicate(req, plan, evidence_items, *, client=None):
    """graph.OVERRIDES["adjudicate"]: one candidate per evidence item with an extracted value (conflict when the
    values differ); none -> insufficient."""
    from types import SimpleNamespace

    from eidos.copilot.contracts import AdjudicationResult

    valued = [e for e in evidence_items if (e.extracted or {}).get("value") is not None]
    if not valued:
        res = AdjudicationResult(requirement_id=req.id, candidates=[], insufficient=True, missing_fields=["value"])
        return SimpleNamespace(result=res, accepted=[], rejected=[])
    dump = [e.model_dump(mode="json") for e in valued]
    cands = [{"value": e.extracted["value"], "unit": e.extracted.get("unit"), "evidence": [x],
              "basis": "direct_extraction", "notes": "", "handles": [f"E{i + 1}"]}
             for i, (e, x) in enumerate(zip(valued, dump, strict=True))]
    conflicts = []
    if len({c["value"] for c in cands}) > 1:
        conflicts = [{"kind": "value_mismatch", "values": [{"value": c["value"]} for c in cands],
                      "handles": [h for c in cands for h in c["handles"]], "evidence": dump}]
    return SimpleNamespace(result=AdjudicationResult(requirement_id=req.id, candidates=cands, conflicts=conflicts),
                           accepted=valued, rejected=[])


def build_workbook(salt: str):
    """The synthetic electrical BOQ stored, approved as a boq_agent sheet and normalized -> (workbook, {row: BoqRow})."""
    from eidos.copilot.boq_agent.rows import load_rows
    from eidos.copilot.boq_agent.schema import apply_workflow
    from eidos.copilot.requirements import normalize
    from eidos.copilot.workbook import schema_agent as sa
    from eidos.copilot.workbook.parser import store_workbook

    wb = store_workbook(electrical_boq(salt), f"el_{salt}.xlsx")
    prop, _ = apply_workflow(sa.propose_schema(wb.id, use_llm=False))
    sa.approve_schema(wb.id, prop, "test", None)
    normalize(wb.id)
    return wb, {r.row: r for r in load_rows(str(wb.id))}



# ---------------------------------------------------------------------------------------------- e2e fixtures
HV = ev("HV cable schedule: 1C X 630 sq.mm 33 kV A2XFY XLPE cable, total length 1200 m", value=1200, unit="m")
MV = ev("MV cable schedule: 3C X 240 sq.mm 6.6 kV A2XFY XLPE cable, total length 800 m", value=800, unit="m",
        page=2)
SCOPE = ev("Scope of supply: HV XLPE power cables including cable glands, lugs and termination kits", page=5,
           source_type="text")
PRICE = ev("Price schedule: 1C X 630 sq.mm 33 kV A2XFY XLPE cable, unit rate 1,250.00 per m", page=1,
           version=COM_VERSION, doc="PRICE-SCH-01")


def text_reply(messages):
    user = messages[1]["content"]
    h = next(line.split("]")[0][1:] for line in user.splitlines() if "Scope of supply" in line)
    return {"fields": [{"field": "scope_of_supply", "status": "FOUND", "value": "HV XLPE power cables",
                        "inclusions": ["cable glands", "lugs", "termination kits"], "exclusions": [],
                        "evidence": [h], "source_scope": "item", "reason": "scope clause"},
                       {"field": "remarks", "status": "NOT_FOUND", "value": None, "evidence": [],
                        "source_scope": "none", "reason": "no note"}]}


def accept_all(messages):
    user = messages[1]["content"]
    fields = json.loads(user.split("Field values:\n", 1)[1].split("\n\nCited evidence", 1)[0])
    return {"verdicts": [{"field": f["field"], "decision": "accept", "supported": True, "right_item": True,
                          "reason": "ok"} for f in fields]}


