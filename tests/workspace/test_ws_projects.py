"""Projects API: CRUD, files (upload + run start, link, unlink), project chats."""

from __future__ import annotations

from api_synth import make_image, make_pdf

PROJECT_KEYS = {"id", "name", "description", "instructions", "color", "icon", "archived", "created_at",
                "updated_at", "files_count", "chats_count"}
FILE_KEYS = {"version_id", "filename", "title", "pages", "status", "frozen_at", "run", "added_at", "source"}


def _project(client, **body) -> dict:
    r = client.post("/api/projects", json={"name": "Pump skid", **body})
    assert r.status_code == 201, r.text
    return r.json()


def _upload(client, pid, files, **form):
    return client.post(f"/api/projects/{pid}/files", files=files, data=form)


def test_project_crud(client):
    p = _project(client, description="Tender B224", instructions="Answer in bullet points.", color="#3b82f6",
                 icon="folder")
    assert set(p) == PROJECT_KEYS
    assert p["name"] == "Pump skid" and p["files_count"] == 0 and p["chats_count"] == 0 and p["archived"] is False
    assert p["id"] in [x["id"] for x in client.get("/api/projects").json()]
    got = client.get(f"/api/projects/{p['id']}").json()
    assert got["files"] == [] and got["chats"] == [] and got["instructions"] == "Answer in bullet points."
    q = client.patch(f"/api/projects/{p['id']}", json={"name": "Pump skid B", "instructions": None}).json()
    assert q["name"] == "Pump skid B" and q["instructions"] is None and q["description"] == "Tender B224"
    a = client.patch(f"/api/projects/{p['id']}", json={"archived": True}).json()
    assert a["archived"] is True
    assert p["id"] not in [x["id"] for x in client.get("/api/projects").json()]
    assert p["id"] in [x["id"] for x in client.get("/api/projects", params={"archived": True}).json()]
    assert client.post("/api/projects", json={"name": ""}).status_code == 422
    assert client.get("/api/projects/not-a-uuid").status_code == 422
    assert client.get("/api/projects/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.delete(f"/api/projects/{p['id']}").status_code == 204
    assert client.get(f"/api/projects/{p['id']}").status_code == 404


def test_project_files_upload_link_unlink(client, fake_launch):
    p = _project(client)
    r = _upload(client, p["id"], [("files", ("spec.pdf", make_pdf(2), "application/pdf")),
                                  ("files", ("a.png", make_image(), "image/png")),
                                  ("files", ("b.png", make_image(color=(1, 99, 1)), "image/png"))],
                combine_images="true", process="full")
    assert r.status_code == 200, r.text
    d = r.json()
    assert set(d) == {"files", "runs"}
    assert len(d["files"]) == 2  # the PDF + the two images combined into one document
    assert all(FILE_KEYS <= set(f) and f["source"] == "upload" for f in d["files"])
    assert sorted(f["pages"] for f in d["files"]) == [2, 2]
    assert len(d["runs"]) == 2 and {r_["version_id"] for r_ in d["runs"]} == {f["version_id"] for f in d["files"]}
    assert len(fake_launch) == 2  # one background process per file (worker or `eidos process`)
    files = client.get(f"/api/projects/{p['id']}/files").json()
    assert {f["version_id"] for f in files} == {f["version_id"] for f in d["files"]}
    assert all(f["run"] and f["run"]["state"] in ("queued", "running") for f in files)
    assert client.get("/api/projects").json()[0]["files_count"] >= 0
    assert client.get(f"/api/projects/{p['id']}").json()["files_count"] == 2

    # link an existing library document; no run
    other = client.post("/api/documents", files=[("files", ("lib.pdf", make_pdf(1), "application/pdf"))],
                        data={"process": "none"}).json()["documents"][0]["version_id"]
    n_launch = len(fake_launch)
    lk = client.post(f"/api/projects/{p['id']}/files/link", json={"version_ids": [other]}).json()
    assert [f["version_id"] for f in lk["files"]] == [other] and lk["files"][0]["source"] == "link"
    assert len(fake_launch) == n_launch
    assert client.get(f"/api/projects/{p['id']}").json()["files_count"] == 3

    # unlink only: the document stays in the library
    assert client.delete(f"/api/projects/{p['id']}/files/{other}").status_code == 204
    assert other not in [f["version_id"] for f in client.get(f"/api/projects/{p['id']}/files").json()]
    assert client.get(f"/api/documents/{other}").status_code == 200
    assert client.delete(f"/api/projects/{p['id']}/files/{other}").status_code == 404
    assert _upload(client, p["id"], [("files", ("x.txt", b"hello", "text/plain"))]).status_code == 415
    assert _upload(client, p["id"], [("files", ("y.pdf", make_pdf(1), "application/pdf"))],
                   process="bogus").status_code == 422


def test_project_upload_process_none_starts_nothing(client, fake_launch):
    p = _project(client)
    d = _upload(client, p["id"], [("files", ("n.pdf", make_pdf(1), "application/pdf"))], process="none").json()
    assert len(d["files"]) == 1 and d["runs"] == [] and fake_launch == []
    assert d["files"][0]["status"] == "registered" and d["files"][0]["run"] is None


def test_project_chats_and_delete(client, fake_launch):
    p = _project(client, name="Chats project")
    c1 = client.post("/api/chats", json={"project_id": p["id"], "title": "first"}).json()
    c2 = client.post("/api/chats", json={"project_id": p["id"], "title": "second"}).json()
    loose = client.post("/api/chats", json={"title": "not in a project"}).json()
    assert c1["project_id"] == p["id"] and c1["project_name"] == "Chats project" and loose["project_id"] is None
    ids = [c["id"] for c in client.get("/api/chats", params={"project_id": p["id"]}).json()]
    assert ids == [c2["id"], c1["id"]]  # newest first
    none = [c["id"] for c in client.get("/api/chats", params={"project_id": "none"}).json()]
    assert loose["id"] in none and c1["id"] not in none
    every = [c["id"] for c in client.get("/api/chats").json()]
    assert {c1["id"], c2["id"], loose["id"]} <= set(every)
    detail = client.get(f"/api/projects/{p['id']}").json()
    assert [c["id"] for c in detail["chats"]] == [c2["id"], c1["id"]] and detail["chats_count"] == 2
    # move a chat into / out of the project
    moved = client.patch(f"/api/chats/{loose['id']}", json={"project_id": p["id"]}).json()
    assert moved["project_id"] == p["id"]
    out = client.patch(f"/api/chats/{loose['id']}", json={"project_id": None}).json()
    assert out["project_id"] is None and out["project_name"] is None
    assert client.post("/api/chats", json={"project_id": "00000000-0000-0000-0000-000000000000"}).status_code == 404
    # a file in the project survives the project's deletion; its chats do not
    f = _upload(client, p["id"], [("files", ("keep.pdf", make_pdf(1), "application/pdf"))]).json()["files"][0]
    assert client.delete(f"/api/projects/{p['id']}").status_code == 204
    assert client.get(f"/api/chats/{c1['id']}").status_code == 404
    assert client.get(f"/api/chats/{loose['id']}").status_code == 200
    assert client.get(f"/api/documents/{f['version_id']}").status_code == 200
