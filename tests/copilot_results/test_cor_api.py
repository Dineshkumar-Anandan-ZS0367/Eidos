"""/api/copilot endpoints of package R: runs, answers + HITL #2, bulk approval, export download, report, summary."""

from __future__ import annotations

import io
import time

import pytest
from openpyxl import load_workbook


@pytest.fixture()
def client(cop_db):
    from fastapi.testclient import TestClient

    from eidos.api import create_app

    return TestClient(create_app())


def _run_to_end(client, wid: str, body: dict | None = None) -> dict:
    r = client.post(f"/api/copilot/workbooks/{wid}/runs", json=body or {})
    assert r.status_code == 201, r.text
    run = r.json()
    end = time.monotonic() + 30
    while time.monotonic() < end:
        run = client.get(f"/api/copilot/runs/{run['id']}").json()
        if run["state"] in ("completed", "failed", "killed", "paused"):
            return run
        time.sleep(0.05)
    raise AssertionError(run)


def test_run_endpoints(client, workbook, h):
    wid = workbook()
    h.standard_reqs(wid)
    run = _run_to_end(client, wid, {"concurrency": 2})
    assert run["state"] == "completed" and run["progress"]["done"] == run["progress"]["total"] == 7
    assert run["can"] == {"pause": False, "resume": False, "kill": False} and run["events"]
    ev = client.get(f"/api/copilot/runs/{run['id']}/events").json()
    assert ev["items"] and ev["items"][-1]["kind"] == "completed"
    after = client.get(f"/api/copilot/runs/{run['id']}/events", params={"after": ev["items"][-2]["id"]}).json()
    assert [e["kind"] for e in after["items"]] == ["completed"]
    assert client.post(f"/api/copilot/runs/{run['id']}/pause").status_code == 409
    assert client.get("/api/copilot/runs/not-a-uuid").status_code == 422
    assert client.get("/api/copilot/runs/00000000-0000-0000-0000-000000000000").status_code == 404
    listed = client.get(f"/api/copilot/workbooks/{wid}/runs").json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == run["id"]
    summary = client.get(f"/api/copilot/workbooks/{wid}/summary").json()
    assert summary["latest_run"]["id"] == run["id"] and summary["answers_by_status"] == {"supported": 7}
    assert summary["requirements_by_sheet"] == {"General Civil": 8, "GI": 1}


def test_answers_review_flow(client, workbook, h):
    wid = workbook()
    reqs = h.standard_reqs(wid)
    _run_to_end(client, wid)
    page = client.get(f"/api/copilot/workbooks/{wid}/answers").json()
    assert page["total"] == 7 and page["counts"] == {"supported": 7}
    gi = client.get(f"/api/copilot/workbooks/{wid}/answers", params={"sheet": "GI"}).json()
    assert gi["total"] == 1 and gi["items"][0]["cell"] == "C5"
    by_cell = {a["cell"]: a for a in page["items"] if a["sheet_name"] == "General Civil"}
    d5 = by_cell["D5"]
    detail = client.get(f"/api/copilot/answers/{d5['id']}").json()
    assert detail["requirement"]["id"] == reqs["D5"] and detail["evidence"][0]["crop_url"].startswith("/api/pages/")
    assert detail["validation"]["unit_valid"] is True

    r = client.post(f"/api/copilot/answers/{d5['id']}/approve", json={"note": "ok"}, headers={"X-Eidos-User": "ann"})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["reviewed_by"] == "ann"
    r = client.post(f"/api/copilot/answers/{by_cell['E5']['id']}/correct",
                    json={"value": 11, "unit": "Cum", "note": "BBS"})
    assert r.json()["corrected_value"] == {"value": 11, "unit": "Cum"} and r.json()["status"] == "approved"
    r = client.post(f"/api/copilot/answers/{by_cell['F5']['id']}/reject", json={"note": "wrong"})
    assert r.json()["status"] == "rejected"
    assert client.post(f"/api/copilot/answers/{by_cell['F5']['id']}/correct", json={"value": ""}).status_code == 422
    assert client.post("/api/copilot/answers/00000000-0000-0000-0000-000000000000/approve").status_code == 404

    assert client.post(f"/api/copilot/workbooks/{wid}/answers/approve-bulk",
                       json={"status": "conflict"}).status_code == 422
    bulk = client.post(f"/api/copilot/workbooks/{wid}/answers/approve-bulk", json={"status": "supported"}).json()
    assert bulk["approved"] == bulk["count"] == 4
    approved = client.get(f"/api/copilot/workbooks/{wid}/answers", params={"status": "approved"}).json()
    assert approved["total"] == 6 and approved["counts"]["rejected"] == 1

    # export: approved values only, as a download
    r = client.post(f"/api/copilot/workbooks/{wid}/export", json={"approved_only": True})
    assert r.status_code == 200 and r.headers["x-copilot-written"] == "6"
    assert "synthetic_copilot.xlsx" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb["General Civil"]["E5"].value == 11 and wb["General Civil"]["F5"].value is None
    assert "Copilot Evidence" not in wb.sheetnames  # evidence: companion workbook + report
    r = client.post(f"/api/copilot/workbooks/{wid}/export", params={"approved_only": False})
    assert "synthetic_copilot_draft.xlsx" in r.headers["content-disposition"]

    html = client.get(f"/api/copilot/workbooks/{wid}/report")
    assert html.status_code == 200 and html.headers["content-type"].startswith("text/html")
    assert "/api/pages/" in html.text
    js = client.get(f"/api/copilot/workbooks/{wid}/report", params={"format": "json"}).json()
    assert js["summary"]["by_status"]["approved"] == 6
    assert client.get(f"/api/copilot/workbooks/{wid}/report", params={"format": "pdf"}).status_code == 422


def test_run_conflict_and_missing_workbook(client, workbook, h, monkeypatch):
    monkeypatch.setenv("EIDOS_COP_R_SLOW_S", "0.2")
    wid = workbook()
    h.standard_reqs(wid)
    r = client.post(f"/api/copilot/workbooks/{wid}/runs", json={"concurrency": 1})
    assert r.status_code == 201
    assert client.post(f"/api/copilot/workbooks/{wid}/runs", json={}).status_code == 409
    rid = r.json()["id"]
    k = client.post(f"/api/copilot/runs/{rid}/kill")
    assert k.status_code == 200 and k.json()["state"] == "killed"
    assert client.post("/api/copilot/workbooks/00000000-0000-0000-0000-000000000000/runs", json={}).status_code == 404
    assert client.get("/api/copilot/workbooks/00000000-0000-0000-0000-000000000000/answers").status_code == 404
