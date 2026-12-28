"""Audit trail: chat deletes (single and bulk), renames and moves, project changes, and the Admin audit listing."""

from __future__ import annotations


def _audit(client, **params):
    r = client.get("/api/admin/audit", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def _chat(client, title=None, project_id=None):
    body = {"title": title} if title else {}
    if project_id:
        body["project_id"] = project_id
    r = client.post("/api/chats", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_delete_chat_is_audited_with_what_was_removed(client):
    c = _chat(client, "Audit me")
    r = client.post(f"/api/chats/{c['id']}/messages?stream=false", json={"content": "hello there", "use_llm": False})
    assert r.status_code == 200, r.text
    r = client.delete(f"/api/chats/{c['id']}", headers={"user-agent": "pytest-agent"})
    assert r.status_code == 204
    assert client.get(f"/api/chats/{c['id']}").status_code == 404
    rows = _audit(client, target_id=c["id"])
    row = next(x for x in rows if x["action"] == "chat.delete")
    assert "Audit me" in row["summary"] and row["details"]["messages"] == 2
    assert row["details"]["first_question"] == "hello there"
    assert row["client"]["user_agent"] == "pytest-agent"


def test_rename_pin_and_move_are_audited(client):
    p = client.post("/api/projects", json={"name": "Audit project"}).json()
    c = _chat(client, "Before")
    client.patch(f"/api/chats/{c['id']}", json={"title": "After"})
    client.patch(f"/api/chats/{c['id']}", json={"pinned": True})
    client.patch(f"/api/chats/{c['id']}", json={"project_id": p["id"]})
    actions = [x["action"] for x in _audit(client, target_id=c["id"])]
    assert {"chat.rename", "chat.pin", "chat.move"} <= set(actions)
    move = next(x for x in _audit(client, target_id=c["id"]) if x["action"] == "chat.move")
    assert "Audit project" in move["summary"]
    assert any(x["action"] == "project.create" for x in _audit(client, target_id=p["id"]))


def test_bulk_delete_needs_confirm_and_is_audited(client):
    keep_project = client.post("/api/projects", json={"name": "Keep me"}).json()
    in_project = _chat(client, "In project", project_id=keep_project["id"])
    a, b = _chat(client, "Loose A"), _chat(client, "Loose B")
    assert client.delete("/api/chats").status_code == 400  # confirm required
    r = client.delete("/api/chats", params={"confirm": "true"})
    assert r.status_code == 200 and r.json()["deleted"] >= 2
    assert client.get(f"/api/chats/{a['id']}").status_code == 404
    assert client.get(f"/api/chats/{b['id']}").status_code == 404
    assert client.get(f"/api/chats/{in_project['id']}").status_code == 200  # project chats untouched
    bulk = _audit(client, action="chat.delete_all")[0]
    titles = {c["title"] for c in bulk["details"]["chats"]}
    assert {"Loose A", "Loose B"} <= titles and "In project" not in titles


def test_project_delete_and_audit_filters(client):
    p = client.post("/api/projects", json={"name": "Temp project"}).json()
    _chat(client, "Temp chat", project_id=p["id"])
    assert client.delete(f"/api/projects/{p['id']}").status_code == 204
    row = _audit(client, action="project.delete", target_id=p["id"])[0]
    assert row["details"]["chats"] == ["Temp chat"]
    assert all(x["action"].startswith("project.") for x in _audit(client, action="project.*"))
    assert _audit(client, q="Temp project")


def test_locked_chat_is_protected(client):
    c = _chat(client, "Keep safe")
    assert client.patch(f"/api/chats/{c['id']}", json={"locked": True}).json()["locked"] is True
    assert client.delete(f"/api/chats/{c['id']}").status_code == 423
    assert client.patch(f"/api/chats/{c['id']}", json={"title": "x"}).status_code == 423
    assert client.patch(f"/api/chats/{c['id']}", json={"archived": True}).status_code == 423
    assert client.patch(f"/api/chats/{c['id']}", json={"pinned": True}).status_code == 200  # pin still allowed
    client.delete("/api/chats", params={"confirm": "true"})
    assert client.get(f"/api/chats/{c['id']}").status_code == 200  # bulk delete skipped it
    client.patch(f"/api/chats/{c['id']}", json={"locked": False})
    assert client.delete(f"/api/chats/{c['id']}").status_code == 204
    acts = [x["action"] for x in _audit(client, target_id=c["id"])]
    assert {"chat.lock", "chat.unlock", "chat.delete"} <= set(acts)


def test_archived_chats_listing(client):
    c = _chat(client, "Old stuff")
    client.patch(f"/api/chats/{c['id']}", json={"archived": True})
    assert c["id"] not in {x["id"] for x in client.get("/api/chats").json()}
    assert c["id"] in {x["id"] for x in client.get("/api/chats", params={"archived": "true"}).json()}
