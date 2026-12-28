"""Workbook API (router mounted under /api/copilot exactly as package R does)."""

from __future__ import annotations

import pytest
import synth
from fastapi import FastAPI
from fastapi.testclient import TestClient

from eidos.copilot.api_workbook import router

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router, prefix="/api/copilot")
    return TestClient(app)


def _upload(client, *names):
    files = [("files", (f"{n}.xlsx", synth.ALL[n](f"api-{n}"), XLSX)) for n in names]
    return client.post("/api/copilot/workbooks", files=files)


def test_full_flow(client):
    r = _upload(client, "civil", "electrical")
    assert r.status_code == 201, r.text
    wbs = r.json()["workbooks"]
    assert [w["filename"] for w in wbs] == ["civil.xlsx", "electrical.xlsx"] and r.json()["errors"] == []
    wid = wbs[0]["id"]
    assert {w["id"] for w in client.get("/api/copilot/workbooks").json()["workbooks"]} == {w["id"] for w in wbs}

    r = client.post(f"/api/copilot/workbooks/{wid}/profile")
    assert r.status_code == 200 and r.json()["kind"] == "profile"
    assert [s["sheet_name"] for s in r.json()["profile"]["sheets"]] == ["SOR_Note", "General Civil", "GI"]
    assert client.get(f"/api/copilot/workbooks/{wid}/profile").json()["version"] == 1

    r = client.post(f"/api/copilot/workbooks/{wid}/propose", json={"use_llm": False})
    assert r.status_code == 200 and r.json()["meta"]["source"] == "deterministic"
    proposal = r.json()["proposal"]
    assert client.get(f"/api/copilot/workbooks/{wid}/proposal").json()["id"] == r.json()["id"]

    proposal["sheets"][1]["ambiguities"].append("engineer note")
    r = client.put(f"/api/copilot/workbooks/{wid}/proposal", json={"proposal": proposal, "actor": "ana"})
    assert r.status_code == 200 and r.json()["version"] == 2

    r = client.post(f"/api/copilot/workbooks/{wid}/approve", json={"actor": "ana", "note": "ok"})
    assert r.status_code == 200 and r.json()["kind"] == "approved"
    assert "engineer note" in r.json()["schema"]["sheets"][1]["ambiguities"]

    r = client.post(f"/api/copilot/workbooks/{wid}/normalize")
    assert r.status_code == 200
    assert r.json()["count"] == 51 and r.json()["by_status"] == {"pending": 50, "skipped_existing": 1}
    assert r.json()["by_sheet"] == {"General Civil": 35, "GI": 16}

    r = client.get(f"/api/copilot/workbooks/{wid}/requirements", params={"sheet": "General Civil", "limit": 5})
    body = r.json()
    assert body["total"] == 35 and len(body["items"]) == 5 and body["items"][0]["sheet_name"] == "General Civil"
    r = client.get(f"/api/copilot/workbooks/{wid}/requirements", params={"status": "skipped_existing"})
    item = r.json()["items"][0]
    assert item["target"]["cell"] == "G14" and item["existing"]["kind"] == "formula"

    d = client.get(f"/api/copilot/workbooks/{wid}").json()
    assert d["status"] == "normalized" and d["approved"]["kind"] == "approved"
    assert d["requirements"]["total"] == 51
    gc = next(s for s in d["sheets"] if s["name"] == "General Civil")
    assert gc["table_type"] == "location_matrix" and gc["item_rows"] == 7


def test_errors(client):
    assert client.get("/api/copilot/workbooks/not-a-uuid").status_code == 422
    missing = "00000000-0000-0000-0000-000000000001"
    assert client.get(f"/api/copilot/workbooks/{missing}").status_code == 404
    assert client.post(f"/api/copilot/workbooks/{missing}/profile").status_code == 404
    r = client.post("/api/copilot/workbooks", files=[("files", ("bad.xlsx", b"nope", XLSX))])
    assert r.status_code == 422 and r.json()["detail"]["errors"][0]["filename"] == "bad.xlsx"
    wid = _upload(client, "piping").json()["workbooks"][0]["id"]
    assert client.get(f"/api/copilot/workbooks/{wid}/proposal").status_code == 404
    assert client.post(f"/api/copilot/workbooks/{wid}/normalize").status_code == 404  # nothing approved yet
    prop = client.post(f"/api/copilot/workbooks/{wid}/propose", json={"use_llm": False}).json()["proposal"]
    prop["sheets"][1]["columns"][0]["column"] = "ZZZ"
    r = client.post(f"/api/copilot/workbooks/{wid}/approve", json={"proposal": prop})
    assert r.status_code == 422 and any("ZZZ" in e for e in r.json()["detail"]["errors"])
