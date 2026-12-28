"""Meta, upload, documents, processing launch and jobs endpoints (synthetic files; jobs.launch faked)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pymupdf
from api_synth import make_image, make_pdf, make_tiff

STAGE_KEYS = {"name", "order", "label", "state", "counts", "seconds", "pages_done", "pages_failed", "message"}
JOB_KEYS = {"id", "version_id", "label", "state", "started_at", "finished_at", "exit_code", "command", "log_tail"}


def _stored_pdf(vid: str) -> Path:
    from eidos.storage import get_storage
    from eidos.ui_data import read

    return get_storage().local_path(read.version(vid)["source_uri"])


def _pages(path: Path) -> int:
    with pymupdf.open(str(path)) as d:
        return d.page_count


# ---------------------------------------------------------------------------------------------- meta
def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    d = r.json()
    assert d["db"] is True and isinstance(d["qdrant"], bool)
    assert set(d["docling"]) >= {"url", "ok"} and d["version"]


def test_config(client):
    d = client.get("/api/config").json()
    names = [s["name"] for s in d["stages"]]
    assert names[:2] == ["register_pages", "render"] and all({"name", "order", "label"} <= set(s) for s in d["stages"])
    assert d["presets"]["toc"] == ["register_pages", "render", "triage", "toc", "toc_assign"]
    assert d["presets"]["full"] == names
    assert "toc_assign" not in d["presets"]["extract"] and d["presets"]["extract"]
    assert d["upload"]["accept"] == [".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"]
    assert d["upload"]["max_mb"] > 0 and d["streamlit_url"] and d["webui_url"]


# ---------------------------------------------------------------------------------------------- upload
def test_upload_single_pdf_and_duplicate(client):
    pdf = make_pdf(3)
    r = client.post("/api/documents", files=[("files", ("Spec Sheet A.pdf", pdf, "application/pdf"))],
                    data={"process": "none", "title": "My spec", "page_offset": "10"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["jobs"] == [] and len(d["documents"]) == 1
    doc = d["documents"][0]
    assert doc["duplicate"] is False and doc["pages"] == 3 and doc["filename"] == "Spec_Sheet_A.pdf"
    from eidos.ui_data import read

    v = read.version(doc["version_id"])
    assert v["title"] == "My spec" and v["page_offset"] == 10
    from eidos.ui_data.read import _scalar

    orig = _scalar("SELECT metadata->>'original_path' FROM documents WHERE id = :d", d=v["document_id"])
    assert "/uploads/" in orig and orig.endswith("Spec_Sheet_A.pdf")
    # same bytes again -> the existing version, duplicate: true
    r2 = client.post("/api/documents", files=[("files", ("again.pdf", pdf, "application/pdf"))],
                     data={"process": "none"})
    d2 = r2.json()["documents"][0]
    assert d2["duplicate"] is True and d2["version_id"] == doc["version_id"]


def test_upload_images_combined(client):
    files = [("files", (f"scan_{i}.png", make_image("PNG", (i * 60, 10, 10)), "image/png")) for i in range(3)]
    files.append(("files", ("photo.jpg", make_image("JPEG"), "image/jpeg")))
    r = client.post("/api/documents", files=files, data={"combine_images": "true", "process": "none"})
    assert r.status_code == 200, r.text
    docs = r.json()["documents"]
    assert len(docs) == 1 and docs[0]["pages"] == 4
    assert docs[0]["sources"] == ["scan_0.png", "scan_1.png", "scan_2.png", "photo.jpg"]
    assert _pages(_stored_pdf(docs[0]["version_id"])) == 4


def test_upload_images_separate(client):
    files = [("files", (f"sep_{i}.png", make_image("PNG"), "image/png")) for i in range(2)]
    docs = client.post("/api/documents", files=files, data={"process": "none"}).json()["documents"]
    assert len(docs) == 2 and all(d["pages"] == 1 for d in docs)


def test_upload_multiframe_tiff(client):
    r = client.post("/api/documents", files=[("files", ("frames.tiff", make_tiff(3), "image/tiff"))],
                    data={"process": "none"})
    assert r.status_code == 200, r.text
    doc = r.json()["documents"][0]
    assert doc["pages"] == 3 and _pages(_stored_pdf(doc["version_id"])) == 3


def test_upload_rejects_extension(client):
    r = client.post("/api/documents", files=[("files", ("notes.docx", b"PK\x03\x04", "application/octet-stream"))])
    assert r.status_code == 415 and "unsupported" in r.json()["detail"]


def test_upload_rejects_broken_pdf(client):
    r = client.post("/api/documents", files=[("files", ("broken.pdf", b"not a pdf", "application/pdf"))],
                    data={"process": "none"})
    assert r.status_code == 422


def test_upload_launches_processing(client, fake_launch):
    r = client.post("/api/documents", files=[("files", ("toc_only.pdf", make_pdf(1), "application/pdf"))],
                    data={"process": "toc"})
    d = r.json()
    assert len(d["jobs"]) == 1 and d["jobs"][0]["version_id"] == d["documents"][0]["version_id"]
    run_id = d["jobs"][0]["run_id"]  # processing is a background run (eidos.runs)
    assert fake_launch[0]["args"] == ["run-worker", run_id, "--attempt", "1"]
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["stages"] == ["register_pages", "render", "triage", "toc", "toc_assign"] and run["preset"] == "toc"


# ---------------------------------------------------------------------------------------------- documents
def test_documents_list_and_detail(client, rendered):
    lst = client.get("/api/documents").json()
    row = next(x for x in lst if x["version_id"] == rendered["version_id"])
    assert set(row) >= {"version_id", "document_id", "filename", "title", "pages", "status", "created_at",
                        "progress", "job"}
    assert row["pages"] == 2 and row["status"] == "ready"
    assert set(row["progress"]) == {"done_stages", "total_stages", "current_stage", "failed_stages", "pct"}
    assert row["progress"]["done_stages"] == 2 and row["progress"]["failed_stages"] == []
    d = client.get(f"/api/documents/{rendered['version_id']}").json()
    assert set(d) >= {"version_id", "filename", "title", "pages", "status", "created_at", "stages", "coverage",
                      "review_open", "graph", "job"}
    st = {s["name"]: s for s in d["stages"]}
    assert all(set(s) == STAGE_KEYS for s in d["stages"])
    assert st["register_pages"]["state"] == "done" and st["render"]["state"] == "done"
    assert st["render"]["pages_done"] == 2 and st["render"]["pages_failed"] == 0
    assert st["toc"]["state"] == "pending"
    assert d["coverage"] is None and d["review_open"] == 0 and d["graph"]["stored_edges"] == 0
    assert client.get("/api/documents/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.get("/api/documents/not-a-uuid").status_code == 422


def test_detail_running_stage_and_coverage(client, graph_version, fake_launch):
    vid = str(graph_version["version_id"])
    from sqlalchemy import text

    from eidos.db.session import session_scope

    with session_scope() as s:
        s.execute(text("UPDATE document_versions SET status = 'toc', stage_status = CAST(:ss AS jsonb) "
                       "WHERE id = :v"), {"v": vid, "ss": json.dumps({
                           "register_pages": {"ok": True, "counts": {"pages": 5, "seconds": 1.5}},
                           "render": {"ok": True, "counts": {}, "stale": True, "stale_because": "register_pages"},
                           "triage": {"ok": False, "counts": {}, "message": "boom"}})})
    r = client.post(f"/api/documents/{vid}/process", json={"preset": "toc"})
    assert r.status_code == 200
    d = client.get(f"/api/documents/{vid}").json()
    st = {s["name"]: s for s in d["stages"]}
    assert st["toc"]["state"] == "running" and st["register_pages"]["seconds"] == 1.5
    assert st["render"]["state"] == "stale" and st["triage"]["state"] == "failed"
    assert st["triage"]["message"] == "boom" and d["job"]["state"] == "running"
    assert d["coverage"] == {"complete": 3, "partial": 1, "failed": 1, "words_total": 0, "residual_words": 0}
    assert d["review_open"] >= 1 and d["graph"]["stored_edges"] >= 9 and d["graph"]["structural_edges"] > 0


# ---------------------------------------------------------------------------------------------- process / jobs
def test_process_busy_409_and_jobs(client, rendered, fake_launch):
    vid = rendered["version_id"]
    r = client.post(f"/api/documents/{vid}/process", json={"preset": "retry", "pages": "1-2", "workers": 2})
    assert r.status_code == 200, r.text
    job_id, run_id = r.json()["job_id"], r.json()["run_id"]
    assert fake_launch[0]["args"] == ["run-worker", run_id, "--attempt", "1"]
    run = client.get(f"/api/runs/{run_id}").json()
    assert (run["pages"], run["force"], run["workers"], run["preset"]) == ("1-2", True, 2, "retry")
    assert client.post(f"/api/documents/{vid}/process", json={}).status_code == 409
    assert client.post(f"/api/documents/{vid}/process", json={"preset": "bogus"}).status_code == 422
    j = client.get(f"/api/jobs/{job_id}").json()
    assert set(j) == JOB_KEYS and j["state"] == "running" and j["version_id"] == vid
    assert j["log_tail"][-1] == "line 2" and j["command"].startswith("uv run eidos run-worker")
    lst = client.get("/api/jobs", params={"version_id": vid}).json()
    assert lst[0]["id"] == job_id and all(x["version_id"] == vid for x in lst)
    row = next(x for x in client.get("/api/documents").json() if x["version_id"] == vid)
    assert row["job"] == {"id": job_id, "state": "running"}
    # finished -> done; the version accepts a new run
    p = Path(fake_launch[0]["meta"])
    m = json.loads(p.read_text())
    m.update(exit_code=0, finished_at="2026-12-02T10:05:00")
    p.write_text(json.dumps(m))
    assert client.get(f"/api/jobs/{job_id}").json()["state"] == "done"
    r = client.post(f"/api/documents/{vid}/process", json={"stages": ["render"], "force": True})
    assert r.status_code == 200
    assert fake_launch[1]["args"] == ["run-worker", r.json()["run_id"], "--attempt", "1"]
    run = client.get(f"/api/runs/{r.json()['run_id']}").json()
    assert run["stages"] == ["render"] and run["force"] is True
    assert client.get("/api/jobs/does-not-exist").status_code == 404
    assert client.post(f"/api/documents/{vid}/process", json={"stages": ["nope"]}).status_code == 422


def test_cancel_job(client):
    """A real detached child (sleep) recorded as a job: cancel signals its process group and records it."""
    from eidos.ui_data import jobs

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    d = jobs.log_dir()
    meta = {"label": "cancel_test", "version_id": None, "args": [], "command": "sleep", "log": str(d / "c.log"),
            "meta": str(d / "zz_cancel_test.json"), "started_at": "2026-12-02T10:00:00", "pid": proc.pid,
            "exit_code": None, "finished_at": None}
    Path(meta["meta"]).write_text(json.dumps(meta))
    try:
        assert client.get("/api/jobs/zz_cancel_test").json()["state"] == "running"
        assert client.post("/api/jobs/zz_cancel_test/cancel").json() == {"ok": True}
        proc.wait(timeout=10)
        j = client.get("/api/jobs/zz_cancel_test").json()
        assert j["state"] == "cancelled" and j["finished_at"]
        assert client.post("/api/jobs/zz_cancel_test/cancel").json() == {"ok": False}
    finally:
        if proc.poll() is None:
            proc.kill()
        Path(meta["meta"]).unlink(missing_ok=True)


def test_delete_document(client, fake_launch):
    doc = client.post("/api/documents", files=[("files", ("to_delete.pdf", make_pdf(1), "application/pdf"))],
                      data={"process": "none"}).json()["documents"][0]
    vid = doc["version_id"]
    src = _stored_pdf(vid)
    client.post(f"/api/documents/{vid}/process", json={})
    assert client.delete(f"/api/documents/{vid}").status_code == 409  # job running
    m = Path(fake_launch[0]["meta"])
    m.write_text(json.dumps({**json.loads(m.read_text()), "exit_code": 0}))
    assert client.delete(f"/api/documents/{vid}").status_code == 204
    assert client.get(f"/api/documents/{vid}").status_code == 404
    assert src.exists()  # files stay on disk
