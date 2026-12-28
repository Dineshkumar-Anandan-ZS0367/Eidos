"""Real-pack acceptance (opt-in): the processed Afcon pack must answer the Gate House drawing request with its own
sheet on both chat engines, and the Copilot workbooks must be recognised by content. Read-only over the live
database / Qdrant / storage (plus the query log row every answer writes); calls the ColQwen query encoder.
Run:  EIDOS_LIVE_ACCEPTANCE=1 uv run --no-sync pytest -q -p no:cacheprovider tests/acceptance
Skipped when the flag is not set or the pack version is not in the configured database."""

from __future__ import annotations

import os

import pytest

PACK = os.environ.get("EIDOS_LIVE_PACK_VERSION", "38ef30e8-9839-44bf-90df-b5f2e2d86748")
QUESTIONS = ['Can you please go to the schematics engineering drawing image for "GATE HOUSE"?',
             "Can you please find the engineering drawing schematic image for 'GATE HOUSE'",
             "Find the Gate House drawing in this document and give its page.",
             '"Can you please go to the schematics engineering drawing image for GATE HOUSE?"']  # pasted, quoted

pytestmark = pytest.mark.skipif(not os.environ.get("EIDOS_LIVE_ACCEPTANCE"), reason="live pack acceptance is opt-in")


@pytest.fixture(scope="module")
def pack():
    from eidos.ui_data.read import _rows

    try:
        rows = _rows("SELECT p.id::text AS id FROM pages p WHERE p.document_version_id::text = :v AND "
                     "p.page_number = 3259", v=PACK)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"live database not reachable: {e}")
    if not rows:
        pytest.skip("the processed pack is not in this database")
    return {"version_id": PACK, "gate_house_page_id": rows[0]["id"]}


@pytest.mark.parametrize("engine", ["toc", "evidence"])
@pytest.mark.parametrize("question", QUESTIONS)
def test_gate_house_request_returns_its_sheet(pack, engine, question):
    from eidos.api import chat

    out = chat.answer(question, [], None, None, version_ids=[pack["version_id"]], engine=engine)
    assert out["ok"] and out["meta"]["answer_mode"] == "drawing_lookup"
    d = out["meta"]["drawing"]
    assert d["status"] == "verified" and d["pages"][0]["page_id"] == pack["gate_house_page_id"]
    assert d["pages"][0]["page_number"] == 3259 and "3259" in out["content"]
    assert "7911" not in out["content"] and "NVR" not in out["content"]


def test_copilot_workbooks_are_recognised_by_content(pack):
    from eidos.copilot import chat_context as C
    from eidos.storage import get_storage
    from eidos.ui_data.read import _rows

    wbs = _rows("SELECT id::text AS id, filename, storage_uri FROM copilot_workbooks")
    if not wbs:
        pytest.skip("no Copilot workbooks")
    for w in wbs:
        res = C.resolve_upload(w["filename"], get_storage().get_bytes(w["storage_uri"]))
        assert res["matched"] and res["workbook"]["workbook_id"] in {x["id"] for x in wbs}
