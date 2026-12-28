"""Chat API: explicit drawing requests answered with the verified page image (both engines), and processed BOQ
workbooks dropped in a chat (linked by content, never re-processed; row questions answered from the stored Copilot
evidence). Own test database; a synthetic 3-sheet PDF goes through the real register_pages / render / triage stages
(page images + stored words). Only the ColQwen and text-embedding searches are scripted (no model endpoint).

Regression cases (task spec): A Gate House retrieval through the chat, B vision not blocked by text, E not verified,
F processed spreadsheet upload without reprocessing, G spreadsheet row evidence, H active document switching /
no cross-chat leakage, J the image the frontend shows is the served page image."""

from __future__ import annotations

import hashlib
import uuid
from types import SimpleNamespace

import pymupdf
import pytest
from conftest import _TMP, _delete_version, use_api_env

QUESTION = 'Can you please go to the schematics engineering drawing image for "GATE HOUSE"?'


def _sheet_pdf() -> bytes:
    """p1 a specification page that mentions the gate house; p2 the GATE HOUSE drawing (title block bottom right);
    p3 an unrelated CCTV / PIDS single line diagram."""
    doc = pymupdf.open()
    doc.set_metadata({"subject": f"eidos-drawing-test-{uuid.uuid4()}"})
    p = doc.new_page(width=595, height=842)
    p.insert_text((60, 100), "6. Gate House: R.C.C. framed structure with toilet and security room.", fontsize=11)
    for title, sub, label in (("GATE HOUSE", "PLANS, ELEVATIONS & SECTION", "GROUND FLOOR PLAN"),
                              ("CCTV & PIDS", "SINGLE LINE DIAGRAM", "NVR SERVER")):
        p = doc.new_page(width=1191, height=842)
        p.draw_rect(pymupdf.Rect(20, 20, 1171, 822), color=(0, 0, 0), width=1)
        p.draw_rect(pymupdf.Rect(100, 150, 600, 500), color=(0, 0, 1), width=2)
        p.insert_text((120, 540), label, fontsize=12)
        p.insert_text((800, 730), title, fontsize=22)
        p.insert_text((800, 760), sub, fontsize=14)
        p.insert_text((800, 800), "SCALE 1:100", fontsize=7)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture(scope="module")
def sheets(api_db):
    use_api_env()
    from sqlalchemy import text

    from eidos.db.session import session_scope
    from eidos.ingest import register_document
    from eidos.pipeline.runner import run_pipeline
    from eidos.ui_data.read import _rows

    src = _TMP / f"sheets_{uuid.uuid4().hex[:6]}.pdf"
    src.write_bytes(_sheet_pdf())
    vid = register_document(src, title="Drawing request test")
    res = run_pipeline(vid, ["register_pages", "render", "triage"], None, force=False, workers=1)
    assert all(r.ok for r in res.values()), {k: r.message for k, r in res.items()}
    with session_scope() as s:  # the sheets are drawings (classification is not part of this test)
        s.execute(text("UPDATE pages SET page_family = CASE WHEN page_number = 1 THEN 'text' ELSE 'drawing' END "
                       "WHERE document_version_id = :v"), {"v": str(vid)})
        s.execute(text("UPDATE document_versions SET status = 'ready' WHERE id = :v"), {"v": str(vid)})
    pages = {r["page_number"]: str(r["id"]) for r in _rows(
        "SELECT id, page_number FROM pages WHERE document_version_id = :v", v=str(vid))}
    yield {"version_id": str(vid), "pages": pages}
    use_api_env()
    _delete_version(str(vid))


@pytest.fixture()
def scripted(monkeypatch, sheets):
    """ColQwen ranks the unrelated diagram first; text search only finds the diagram and the spec page. The TOC
    engine and the Evidence agent must not be called for a drawing request."""
    from eidos.api import chat
    from eidos.rag import drawing_lookup as D
    from eidos.rag.retrieval_service import RetrievalService

    D.clear_cache()
    calls = {"visual": [], "ask": 0, "evidence": 0}
    pg = sheets["pages"]

    def cand(pid):
        return SimpleNamespace(page_id=pid, region_id=None, bbox=None, channels={"visual": {"raw": 0.5}}, extra={},
                               fused_score=0.5)

    def search_visual(self, query, filters=None, top_k=10, text_page_ids=None, grounded=True):
        calls["visual"].append((query, text_page_ids))
        return [cand(pg[3]), cand(pg[2])] if "gate" in query.lower() else [cand(pg[3])]

    monkeypatch.setattr(RetrievalService, "search_visual", search_visual)
    monkeypatch.setattr(RetrievalService, "search_text", lambda self, q, **kw: [cand(pg[3]), cand(pg[1])])
    monkeypatch.setattr(D, "_visual_available", lambda vids: True)

    def fake_ask(q, v, use_llm=None, **kw):
        calls["ask"] += 1
        return {"answer": "text engine answer", "citations": [], "intent": "semantic_question", "answer_mode": "llm"}

    def fake_evidence(q, v, *, on_step=None, **kw):
        calls["evidence"] += 1
        return {"answer": "evidence engine answer", "citations": [], "answer_mode": "evidence_agent",
                "plan": {"mode": "agent", "steps": []}}

    monkeypatch.setattr(chat, "ask", fake_ask)
    monkeypatch.setattr(chat, "evidence_ask", fake_evidence)
    yield calls
    D.clear_cache()


def _ask(client, chat_id, content):
    r = client.post(f"/api/chats/{chat_id}/messages", params={"stream": "false"}, json={"content": content})
    assert r.status_code == 200, r.text
    return r.json()["assistant_message"]


def _chat(client, sheets, engine="toc"):
    return client.post("/api/chats", json={"scope_version_id": sheets["version_id"], "engine": engine}).json()


# ---------------------------------------------------------------------------------------------- drawings
@pytest.mark.parametrize("engine", ["toc", "evidence"])
def test_a_j_drawing_request_returns_the_verified_page_image(client, sheets, scripted, engine):
    c = _chat(client, sheets, engine)
    m = _ask(client, c["id"], QUESTION)
    meta = m["meta"]
    assert meta["answer_mode"] == "drawing_lookup" and meta["intent"] == "visual_evidence_retrieval"
    assert meta["engine"] == engine and scripted["ask"] == 0 and scripted["evidence"] == 0
    d = meta["drawing"]
    assert d["status"] == "verified" and [p["page_number"] for p in d["pages"]] == [2]
    assert d["pages"][0]["page_id"] == sheets["pages"][2] and d["pages"][0]["level"] == "title_block"
    src = m["sources"][0]
    assert src["page_number"] == 2 and src["status"] == "verified" and src["evidence_kind"] == "page_image"
    assert src["page_link"]["vid"] == sheets["version_id"] and src["page_link"]["page"] == 2
    assert "SINGLE LINE" not in m["content"] and "CCTV" not in m["content"]
    # J: the exact URL the chat UI renders is served, as an image of that page
    for url in (d["pages"][0]["image_url"] + "?max_side=1600", src["thumb_url"]):
        r = client.get(url)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and len(r.content) > 1000
    # B: vision ran over the whole index with the entity, not the conversational sentence
    assert scripted["visual"] and all(tp is None for _q, tp in scripted["visual"])
    assert scripted["visual"][0][0] == "GATE HOUSE"


def test_e_unknown_drawing_is_not_verified_and_no_image_is_shown(client, sheets, scripted):
    c = _chat(client, sheets)
    m = _ask(client, c["id"], "Show me the drawing of the helipad")
    assert m["meta"]["answer_mode"] == "drawing_lookup" and m["meta"]["drawing"]["status"] == "not_verified"
    assert m["sources"] == [] and "could not verify" in m["content"]
    assert scripted["ask"] == 0  # the text engine must not substitute another diagram


def test_content_question_still_goes_to_the_engine(client, sheets, scripted):
    c = _chat(client, sheets)
    m = _ask(client, c["id"], "What is the floor finish of the toilet in the Gate House?")
    assert m["meta"]["answer_mode"] == "llm" and scripted["ask"] == 1 and "drawing" not in m["meta"]


# ---------------------------------------------------------------------------------------------- workbooks
WB_BYTES = b"PK\x03\x04 synthetic processed BOQ workbook " + uuid.uuid4().bytes


@pytest.fixture()
def workbook(api_db, sheets):
    """A workbook the Copilot already processed: one MTO sheet, row 5 answered from the GATE HOUSE sheet (cell
    provenance frozen at fill time), row 6 not found."""
    from eidos.copilot.provenance import provenance_id
    from eidos.db.models import (
        AnswerEvidence,
        CellProvenance,
        EngineeringAnswer,
        EngineeringRequirement,
        Workbook,
    )
    from eidos.db.session import session_scope

    wid = uuid.uuid4()
    with session_scope() as s:
        s.add(Workbook(id=wid, filename="Gate House MTO.xlsx", sha256=hashlib.sha256(WB_BYTES).hexdigest(),
                       storage_uri="file://copilot/missing.xlsx", status="answered",
                       sheets=[{"name": "MTO"}], evidence_version_ids=[sheets["version_id"]]))
        s.flush()
        r5 = EngineeringRequirement(id=uuid.uuid4(), workbook_id=wid, sheet_name="MTO", source_row=5, item_code="1",
                                    description_raw="Vitrified tile flooring - Gate House security room",
                                    target={"cell": "D5"}, status="answered", unit_raw="m2")
        r6 = EngineeringRequirement(id=uuid.uuid4(), workbook_id=wid, sheet_name="MTO", source_row=6, item_code="2",
                                    description_raw="Ceramic tile dado - toilet", target={"cell": "D6"},
                                    status="answered")
        s.add_all([r5, r6])
        s.flush()
        a5 = EngineeringAnswer(id=uuid.uuid4(), requirement_id=r5.id, value={"value": 42, "unit": "m2"},
                               status="supported", basis="direct_extraction", confidence=0.91,
                               reasoning="The ground floor plan of the GATE HOUSE sheet gives the room areas.",
                               validation={})
        a6 = EngineeringAnswer(id=uuid.uuid4(), requirement_id=r6.id, value=None, status="not_found",
                               basis="not_found", reasoning="no candidate value in the evidence", validation={})
        s.add_all([a5, a6])
        s.flush()
        ev = AnswerEvidence(id=uuid.uuid4(), answer_id=a5.id, ref_kind="page",
                            ref_id=uuid.UUID(sheets["pages"][2]), document_version_id=uuid.UUID(sheets["version_id"]),
                            page_id=uuid.UUID(sheets["pages"][2]), page_number=2, source_type="drawing_view",
                            source_text="GROUND FLOOR PLAN - security room 42 m2", retrieval_method="visual",
                            bbox={"x0": 0.08, "y0": 0.17, "x1": 0.5, "y1": 0.6}, role="support", score=0.8)
        s.add(ev)
        s.flush()
        s.add(CellProvenance(id=provenance_id(wid, "MTO", "D5"), workbook_id=wid, sheet_name="MTO",
                             cell_address="D5", requirement_id=r5.id, answer_id=a5.id, field_name="quantity",
                             value={"value": 42, "unit": "m2"}, original_ai_value={"value": 42, "unit": "m2"},
                             fill_method="extracted", status="supported", evidence_ids=[str(ev.id)], validation={},
                             model={}, review={}, history=[]))
    yield {"workbook_id": str(wid)}
    from sqlalchemy import text

    with session_scope() as s:
        s.execute(text("DELETE FROM copilot_cell_provenance WHERE workbook_id = :w"), {"w": str(wid)})
        s.execute(text("DELETE FROM copilot_answer_evidence WHERE answer_id IN (SELECT a.id FROM copilot_answers a "
                       "JOIN copilot_requirements q ON q.id = a.requirement_id WHERE q.workbook_id = :w)"),
                  {"w": str(wid)})
        s.execute(text("DELETE FROM copilot_answers WHERE requirement_id IN (SELECT id FROM copilot_requirements "
                       "WHERE workbook_id = :w)"), {"w": str(wid)})
        s.execute(text("DELETE FROM copilot_requirements WHERE workbook_id = :w"), {"w": str(wid)})
        s.execute(text("DELETE FROM copilot_workbooks WHERE id = :w"), {"w": str(wid)})


def _counts():
    from eidos.ui_data.read import _rows

    return _rows("SELECT (SELECT count(*) FROM document_versions) AS versions, "
                 "(SELECT count(*) FROM pipeline_runs) AS runs, (SELECT count(*) FROM copilot_runs) AS copilot_runs, "
                 "(SELECT count(*) FROM copilot_answers) AS answers")[0]


def test_f_processed_workbook_is_linked_without_reprocessing(client, sheets, workbook, scripted, monkeypatch):
    from eidos.api.routers import projects as ws

    monkeypatch.setattr(ws, "start_run", lambda *a, **k: pytest.fail("a spreadsheet must never start processing"))
    c = client.post("/api/chats", json={}).json()
    before = _counts()
    r = client.post(f"/api/chats/{c['id']}/workbooks",
                    files=[("files", ("renamed copy.xlsx", WB_BYTES, "application/octet-stream")),
                           ("files", ("other.xlsx", b"PK unknown workbook", "application/octet-stream"))])
    assert r.status_code == 200, r.text
    body = r.json()
    assert [w["workbook_id"] for w in body["workbooks"]] == [workbook["workbook_id"]]  # matched by content
    assert body["workbooks"][0]["rows"] == 2 and body["workbooks"][0]["answers"] == 2
    assert body["unmatched"][0]["filename"] == "other.xlsx" and "not processed" in body["unmatched"][0]["reason"]
    assert _counts() == before  # no document version, pipeline run, Copilot run or answer was created
    detail = client.get(f"/api/chats/{c['id']}").json()
    assert [w["workbook_id"] for w in detail["workbooks"]] == [workbook["workbook_id"]]
    modes = [m["meta"].get("answer_mode") for m in detail["messages"]]
    assert modes == ["workbook_link", "workbook_unmatched"]
    assert "Nothing was re-processed" in detail["messages"][0]["content"]
    again = client.post(f"/api/chats/{c['id']}/workbooks",
                        files=[("files", ("x.xlsx", WB_BYTES, "application/octet-stream"))]).json()
    assert len(client.get(f"/api/chats/{c['id']}").json()["messages"]) == 2 and again["workbooks"]  # idempotent


def test_g_row_questions_use_the_stored_copilot_evidence(client, sheets, workbook, scripted):
    c = client.post("/api/chats", json={}).json()
    client.post(f"/api/chats/{c['id']}/workbooks/link", json={"workbook_id": workbook["workbook_id"]})
    m = _ask(client, c["id"], "Show the source drawing for row 5")
    assert m["meta"]["answer_mode"] == "workbook_row" and m["meta"]["intent"] == "spreadsheet_row_evidence"
    assert "42 m2" in m["content"] and "row 5" in m["content"]
    assert m["sources"][0]["page_number"] == 2 and m["sources"][0]["status"] == "copilot_evidence"
    assert m["meta"]["drawing"]["pages"][0]["page_id"] == sheets["pages"][2]
    assert client.get(m["sources"][0]["image_url"]).status_code == 200  # the evidence crop is served
    w = _ask(client, c["id"], "Why was this BOQ item mapped to this drawing?")  # follow-up: the row asked before
    assert w["meta"]["answer_mode"] == "workbook_row" and "reasoning" in w["content"]
    assert "GATE HOUSE sheet" in w["content"]
    e = _ask(client, c["id"], "What evidence supports the quantity in cell D6?")
    assert e["meta"]["answer_mode"] == "workbook_row" and "did not find a value" in e["content"]
    assert scripted["ask"] == 0 and scripted["evidence"] == 0
    um = client.get(f"/api/chats/{c['id']}").json()["messages"]
    user = next(x for x in um if x["role"] == "user")
    assert user["meta"]["scope_workbook_ids"] == [workbook["workbook_id"]]
    assert sheets["version_id"] in user["meta"]["scope_version_ids"]  # the workbook's evidence document is in scope


def test_h_no_leakage_between_chats_and_unlink_switches_context(client, sheets, workbook, scripted):
    linked = client.post("/api/chats", json={}).json()
    other = client.post("/api/chats", json={}).json()
    client.post(f"/api/chats/{linked['id']}/workbooks/link", json={"workbook_id": workbook["workbook_id"]})
    q = "What evidence supports the quantity in row 5?"
    assert _ask(client, other["id"], q)["meta"]["answer_mode"] == "llm"  # another chat never sees the workbook
    assert _ask(client, linked["id"], q)["meta"]["answer_mode"] == "workbook_row"
    assert client.delete(f"/api/chats/{linked['id']}/workbooks/{workbook['workbook_id']}").status_code == 204
    assert client.get(f"/api/chats/{linked['id']}").json()["workbooks"] == []
    assert _ask(client, linked["id"], q)["meta"]["answer_mode"] == "llm"
    assert client.delete(f"/api/chats/{linked['id']}/workbooks/{workbook['workbook_id']}").status_code == 404
