"""Streamlit AppTest smoke tests: every page renders without exceptions (synthetic DB and empty DB)."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

VIEWS = ["documents", "toc", "workspace", "ask", "knowledge", "graph", "quality", "admin"]
UI_DIR = Path(__file__).resolve().parents[2] / "ui"  # (not from conftest: module name is shared)
TIMEOUT = 90


def _script(view: str) -> str:
    return f"""
import sys
sys.path.insert(0, {str(UI_DIR)!r})
import streamlit as st
st.set_page_config(layout="wide")
from uikit import widgets
from views import {view}
widgets.inject_css()
widgets.sidebar()
{view}.render()
"""


def _run(view: str, state: dict | None = None) -> AppTest:
    at = AppTest.from_string(_script(view), default_timeout=TIMEOUT)
    for k, v in (state or {}).items():
        at.session_state[k] = v
    at.run()
    return at


def _ok(at: AppTest) -> None:
    assert not at.exception, [e.value for e in at.exception]
    errs = [e.value for e in at.error]
    assert not errs, errs


@pytest.mark.parametrize("view", VIEWS)
def test_view_renders_with_data(data_db, view):
    at = _run(view, {"version_pick": data_db["version_id"]})
    _ok(at)


@pytest.mark.parametrize("view", VIEWS)
def test_view_renders_on_empty_db(empty_db, view):
    at = _run(view)
    _ok(at)


def test_documents_overview_content(data_db):
    at = _run("documents", {"version_pick": data_db["version_id"]})
    _ok(at)
    labels = {m.label: m.value for m in at.metric}
    assert labels["Pages"] == "4" and labels["TOC documents"] == "4"
    assert any("Needs review" in b.proto.label for b in at.get("badge")) or any(
        "some pages could not be processed" in w.value for w in at.warning)


def test_workspace_selected_object_tables_and_zoom(data_db):
    at = _run("workspace", {"version_pick": data_db["version_id"], "ws_page_in": 1,
                            "ws_selected_object": data_db["obj_pump"], "ws_zoom": 2.0, "ws_layer": "Both",
                            "ws_boiler": True})
    _ok(at)
    assert at.number_input(key="ws_page_in").value == 1
    assert len(at.get("image")) >= 1
    # next page -> page 2 with the table
    at.button(key="ws_next").click().run()
    _ok(at)
    assert at.number_input(key="ws_page_in").value == 2
    # jump by pack page number
    at.number_input(key="ws_pack_in").set_value(1004)
    at.button(key="ws_pack_go").click().run()
    _ok(at)
    assert at.number_input(key="ws_page_in").value == 4


def test_workspace_selected_region(data_db):
    at = _run("workspace", {"version_pick": data_db["version_id"], "ws_page_in": 1,
                            "ws_selected_object": data_db["region_diagram"], "ws_layer": "Regions"})
    _ok(at)


def test_toc_with_selection_and_filters(data_db):
    at = _run("toc", {"version_pick": data_db["version_id"], "toc_selected": data_db["doc_b"], "toc_q": "8210",
                      "toc_ver": "⚠ needs review", "toc_section": "Process"})
    _ok(at)
    assert any("Document number not found" in c.value for c in at.caption)


def test_knowledge_with_entity(data_db):
    at = _run("knowledge", {"version_pick": data_db["version_id"], "kn_entity": data_db["ent_pump"], "kn_depth": 2})
    _ok(at)
    assert at.get("graphviz_chart")


def test_ask_history_and_unavailable_query(data_db):
    at = _run("ask", {"version_pick": data_db["version_id"]})
    _ok(at)
    assert at.get("arrow_data_frame") or at.dataframe


def test_admin_editing_enabled(data_db):
    at = _run("admin", {"version_pick": data_db["version_id"], "admin_ok": True, "adm_rs_key": "ui_test_rules",
                        "adm_pr_key": "ui_test_prompt"})
    _ok(at)


def test_full_app_navigation(data_db):
    at = AppTest.from_file(str(UI_DIR / "app.py"), default_timeout=TIMEOUT)
    at.session_state["version_pick"] = data_db["version_id"]
    at.run()
    _ok(at)
    assert any(m.label == "Pages" for m in at.metric)  # default page = Documents


def _fake_ask_factory(ids: dict, calls: list):
    """Mimics eidos.query.engine.ask() output (nested evidence/toc_node) without embedder/Qdrant/LLM."""
    def fake_ask(question, version_id=None, *, options=None, use_llm=None, top_k=None):
        calls.append({"question": question, "version_id": str(version_id), "use_llm": use_llm})
        node = {"id": ids["doc_a"], "title": "P&ID FLARE KNOCK OUT DRUM", "doc_number": "B224-020-81-41-34213"}
        res = {"text": "Centrifugal pump P-101", "score": 0.9, "signals": {"fts": 0.8}, "object_id": ids["obj_pump"],
               "object_type": "equipment", "document_version_id": ids["version_id"], "page_number": 1,
               "pack_page_number": 1001, "bbox": {"x0": 0.1, "y0": 0.2, "x1": 0.2, "y1": 0.3}, "toc_node": node,
               "evidence": {"page_id": ids["page1"], "page_number": 1, "pack_page_number": 1001,
                            "bbox_normalized": {"x0": 0.1, "y0": 0.2, "x1": 0.2, "y1": 0.3}, "crop_uri": None}}
        return {"question": question, "intent": "lookup", "identifiers": ["P-101"], "keywords": ["pump"],
                "plan": {"toc_candidates": [{"toc_node_id": ids["doc_a"], "title": node["title"],
                                             "doc_number": node["doc_number"], "score": 0.82,
                                             "signals": {"doc_number": 0.0, "trigram": 0.7},
                                             "reasons": ["title trigram"]}],
                         "routing_confidence": 0.82,
                         "scope": {"toc_node_ids": [ids["doc_a"]], "page_count": 2, "pages": ["1-2"]},
                         "fallback_used": False, "fallback_reason": None, "answer_mode": "extractive",
                         "steps": [{"step": "intent", "ms": 1}]},
                "results": [res], "answer": "Most relevant evidence:\n[1] Centrifugal pump P-101",
                "answer_mode": "extractive",
                "citations": [{"n": 1, "page_number": 1, "toc_node": node, "location": "p. 1"}], "latency_ms": 5}
    return fake_ask


def test_ask_flow_with_fake_engine(data_db, monkeypatch):
    import eidos.query

    calls: list = []
    monkeypatch.setattr(eidos.query, "ask", _fake_ask_factory(data_db, calls), raising=False)
    at = _run("ask", {"version_pick": data_db["version_id"]})
    _ok(at)
    at.text_input[0].input("Which pump is on the flare KO drum?")
    at.toggle[0].set_value(False)
    next(b for b in at.button if b.label == "Ask").click()
    at.run()
    _ok(at)
    assert calls and calls[0]["use_llm"] is False and calls[0]["version_id"] == data_db["version_id"]
    assert any("Most relevant evidence" in m.value for m in at.markdown)
    assert any("B224-020-81-41-34213" in m.value for m in at.markdown)  # evidence card
    assert len(at.get("image")) >= 1  # crop of the bbox


def test_toc_review_submit(data_db):
    from eidos.ui_data import read

    at = _run("toc", {"version_pick": data_db["version_id"], "toc_selected": data_db["doc_d"]})
    _ok(at)
    next(b for b in at.button if b.label == "Save review").click()
    at.run()
    _ok(at)
    assert read.review_history(data_db["doc_d"])[0]["action"] == "confirm"


def test_documents_process_form_validation(data_db):
    """Invalid page range is rejected before anything is launched (no background run is started here)."""
    from eidos.ui_data import jobs

    before = len(jobs.list_jobs(limit=100))
    at = _run("documents", {"version_pick": data_db["version_id"]})
    pages = next(t for t in at.text_input if t.label.startswith("Pages"))
    pages.input("1-5; rm -rf /")
    next(b for b in at.button if b.label == "Process").click()
    at.run()
    assert not at.exception
    assert any("Page range" in e.value for e in at.error) or any("not installed" in e.value for e in at.error) \
        or any("installed" in c.value for c in at.caption)
    assert len(jobs.list_jobs(limit=100)) == before
