"""/api/memory: CRUD, review transitions (404 / 409 / 422), labels, scopes, preview == service.render."""

from __future__ import annotations

import uuid

from eidos.db.session import session_scope
from eidos.memory import service as m


def _propose(scope: m.Scope, content: str, topic: str = "general") -> dict:
    with session_scope() as s:
        return m.propose(s, scope, content, topic=topic, source={"refs": {"question": "synthetic"}})


def test_create_get_list(client, make_document):
    doc_id, _ = make_document(1, title="Synthetic tank farm pack")
    r = client.post("/api/memory/entries", json={"scope_kind": "pack", "scope_key": doc_id, "topic": "Numbering",
                                                  "content": "Tank fabrication drawings are numbered 020-T-1xxx."},
                    headers={"X-Eidos-User": "alice"})
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["status"] == "active" and e["topic"] == "numbering" and e["source"]["kind"] == "admin"
    assert e["created_by"] == "alice" and e["scope_label"] == "Synthetic tank farm pack"
    g = client.get(f"/api/memory/entries/{e['id']}")
    assert g.status_code == 200 and g.json()["content"] == e["content"]
    lst = client.get("/api/memory/entries", params={"scope_kind": "pack", "scope_key": doc_id}).json()
    assert lst["total"] == 1 and lst["items"][0]["id"] == e["id"]
    assert client.get("/api/memory/entries", params={"q": "020-T-1xxx"}).json()["total"] >= 1
    assert client.get("/api/memory/entries", params={"status": "proposed", "scope_key": doc_id}).json()["total"] == 0


def test_admin_note_may_hold_values_and_default_actor(client):
    r = client.post("/api/memory/entries", json={"scope_kind": "global", "topic": "units",
                                                  "content": "MT in civil BOQs means 1000 kg."})
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["scope_key"] == "global" and e["scope_label"] == "Global"
    assert e["created_by"] == m.DEFAULTS["default_user"]


def test_create_errors(client):
    assert client.post("/api/memory/entries", json={"scope_kind": "tenant", "scope_key": "x",
                                                     "content": "a note"}).status_code == 422
    assert client.post("/api/memory/entries", json={"scope_kind": "thread", "scope_key": str(uuid.uuid4()),
                                                     "content": "a note"}).status_code == 422
    assert client.post("/api/memory/entries", json={"scope_kind": "user", "scope_key": "bob",
                                                     "content": "   "}).status_code == 422
    too_long = "x" * (m.DEFAULTS["max_entry_chars"] + 1)
    assert client.post("/api/memory/entries", json={"scope_kind": "user", "scope_key": "bob",
                                                     "content": too_long}).status_code == 422
    assert client.post("/api/memory/entries", json={"scope_kind": "pack", "scope_key": "",
                                                     "content": "a note"}).status_code == 422


def test_get_unknown_and_invalid_ids(client):
    assert client.get(f"/api/memory/entries/{uuid.uuid4()}").status_code == 404
    assert client.get("/api/memory/entries/not-a-uuid").status_code == 422
    assert client.post(f"/api/memory/entries/{uuid.uuid4()}/review", json={"action": "approve"}).status_code == 404
    assert client.get("/api/memory/entries", params={"status": "bogus"}).status_code == 422
    assert client.get("/api/memory/entries", params={"scope_kind": "bogus"}).status_code == 422


def test_review_transitions(client):
    e = _propose(m.Scope("user", "carol"), "Isometric BOM tables sit bottom-right.", topic="layout")
    assert e["status"] == "proposed"
    url = f"/api/memory/entries/{e['id']}/review"
    h = {"X-Eidos-User": "reviewer-1"}
    assert client.post(url, json={"action": "enable"}, headers=h).status_code == 409
    assert client.post(url, json={"action": "explode"}, headers=h).status_code == 422
    a = client.post(url, json={"action": "approve", "comment": "seen it"}, headers=h)
    assert a.status_code == 200 and a.json()["status"] == "active"
    assert a.json()["reviewed_by"] == "reviewer-1" and a.json()["review_comment"] == "seen it"
    assert client.post(url, json={"action": "reject"}).status_code == 409
    ed = client.post(url, json={"action": "edit", "content": "Isometric BOM tables sit bottom-right of the sheet.",
                                "topic": "Layout", "comment": "clearer"}).json()
    assert ed["id"] == e["id"] and ed["version"] == a.json()["version"] + 1 and "of the sheet" in ed["content"]
    assert client.post(url, json={"action": "edit", "content": ""}).status_code == 422
    d = client.post(url, json={"action": "disable"}).json()
    assert d["status"] == "disabled"
    assert client.post(url, json={"action": "disable"}).status_code == 409
    en = client.post(url, json={"action": "enable"}).json()
    assert en["status"] == "active"
    actions = [x["action"] for x in en["history"]]
    assert actions == ["create", "approve", "edit", "disable", "enable"]
    assert next(x for x in en["history"] if x["action"] == "edit")["comment"] == "clearer"

    r = _propose(m.Scope("user", "carol"), "COT means Crude Oil Tank farm.", topic="abbreviations")
    rj = client.post(f"/api/memory/entries/{r['id']}/review", json={"action": "reject", "comment": "dup"}).json()
    assert rj["status"] == "rejected"
    assert client.post(f"/api/memory/entries/{r['id']}/review", json={"action": "edit",
                                                                       "content": "x"}).status_code == 409


def test_review_writes_audit(client):
    e = _propose(m.Scope("user", "dave"), "Area codes on plot plans are in the title block.")
    client.post(f"/api/memory/entries/{e['id']}/review", json={"action": "approve"}, headers={"X-Eidos-User": "eve"})
    rows = client.get("/api/admin/audit", params={"action": "memory.approve", "target_id": e["id"]}).json()
    assert rows and rows[0]["actor"] == "eve"


def test_scopes_labels_and_counts(client, make_document, make_workbook):
    doc_id, _ = make_document(1, title="Synthetic piping pack")
    wid, sig = make_workbook("synthetic_tanks_boq.xlsx")
    _propose(m.Scope("pack", doc_id), "Line lists are at the back of the pack.")
    p2 = _propose(m.Scope("pack", doc_id), "Piping isometrics are numbered ISO-xxxx.")
    client.post(f"/api/memory/entries/{p2['id']}/review", json={"action": "approve"})
    client.post("/api/memory/entries", json={"scope_kind": "template", "workbook_id": wid, "topic": "sheet_gi",
                                             "content": "Column C of sheet GI holds the location."})
    rows = {(r["kind"], r["key"]): r for r in client.get("/api/memory/scopes").json()}
    pack = rows[("pack", doc_id)]
    assert pack["label"] == "Synthetic piping pack"
    assert pack["counts"] == {"proposed": 1, "active": 1, "rejected": 0, "disabled": 0}
    tpl = rows[("template", sig)]
    assert tpl["label"] == "synthetic_tanks_boq.xlsx" and tpl["counts"]["active"] == 1
    assert all(k[0] != "thread" for k in rows)
    kinds = [k for k, _ in rows]
    assert kinds == sorted(kinds, key=m.SCOPE_KINDS.index)


def test_threads_hidden_unless_asked(client):
    tid = uuid.uuid4()
    with session_scope() as s:
        m.put_thread_summary(s, tid, "Asked about tank T-101 nozzles.")
    assert client.get("/api/memory/entries", params={"q": "T-101 nozzles"}).json()["total"] == 0
    got = client.get("/api/memory/entries", params={"scope_kind": "thread", "scope_key": str(tid)}).json()
    assert got["total"] == 1 and got["items"][0]["scope_label"].startswith("Chat ")
    with session_scope() as s:
        m.purge_thread(s, tid)


def test_preview_equals_service_render(client, make_document, make_workbook):
    doc_id, vids = make_document(1, title="Synthetic preview pack")
    wid, sig = make_workbook("synthetic_preview.xlsx")
    for body in ({"scope_kind": "pack", "scope_key": doc_id, "topic": "numbering",
                  "content": "Tank drawings are numbered 020-T-1xxx."},
                 {"scope_kind": "template", "scope_key": sig, "topic": "sheet_gi",
                  "content": "Sheet GI lists one location per column."},
                 {"scope_kind": "user", "scope_key": "frank", "content": "Prefer the latest revision."},
                 {"scope_kind": "global", "content": "COT = Crude Oil Tank farm."}):
        assert client.post("/api/memory/entries", json=body).status_code == 201
    hidden = _propose(m.Scope("pack", doc_id), "Proposed notes are not rendered.")

    r = client.get("/api/memory/preview", params={"version_id": vids[0], "header_signature": sig, "user": "frank"})
    assert r.status_code == 200, r.text
    out = r.json()
    with session_scope() as s:
        cfg = m.settings(s, version_id=vids[0])
        scopes = m.scopes_for(s, version_ids=vids, header_signature=sig, user="frank", cfg=cfg)
        assert out["files"] == m.render(s, scopes, cfg)
        assert out["version"] == m.memory_version(s, scopes) != "none"
    assert [(x["kind"], x["key"]) for x in out["scopes"]] == [(sc.kind, sc.key) for sc in scopes]
    assert {x["kind"]: x["label"] for x in out["scopes"]}["pack"] == "Synthetic preview pack"
    assert out["enabled"] is False  # the seed keeps memory off
    assert set(out["files"]) >= {"/memories/pack/AGENTS.md", "/memories/template/AGENTS.md",
                                 "/memories/user/AGENTS.md", "/memories/global/AGENTS.md"}
    assert hidden["content"] not in "".join(out["files"].values())

    by_wb = client.get("/api/memory/preview", params={"version_id": vids[0], "workbook_id": wid,
                                                       "user": "frank"}).json()
    assert by_wb["files"] == out["files"] and by_wb["version"] == out["version"]
    only_global = client.get("/api/memory/preview").json()
    assert [x["kind"] for x in only_global["scopes"]] == ["global"]
    assert client.get("/api/memory/preview", params={"workbook_id": str(uuid.uuid4())}).status_code == 404
    assert client.get("/api/memory/preview", params={"version_id": "nope"}).status_code == 422
