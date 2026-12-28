"""Chat answer engine (toc | evidence): stored per chat, default from the profile, audited changes, dispatch to
the Evidence agent with SSE `step` events, fallback to ask() on failure, unchanged TOC chats, and
POST /api/chats/{id}/evidence-index (an `evidence` run on the chat's processed documents). The agent and ask() are
replaced by recorders; no run worker is started (jobs.launch is faked)."""

from __future__ import annotations

import pytest
from test_ws_chat_attachments import parse_sse

from eidos.api import chat

CITE = {"n": 1, "object_id": None, "object_type": "view", "page_id": "11111111-1111-1111-1111-111111111111",
        "page_number": 4, "printed_label": "Sheet 2", "section_path": ["DOC-9"], "view_label": "SECTION A-A",
        "bbox": {"x0": 0.1, "y0": 0.1, "x1": 0.4, "y1": 0.5}, "snippet": "skid", "uncertain": False,
        "evidence_kind": "drawing_view", "basis": "drawing_shows", "channels": {"visual": {"rank": 1, "raw": 0.7}},
        "image_url": "/api/pages/11111111-1111-1111-1111-111111111111/image", "handle": "E2"}


@pytest.fixture()
def engines(monkeypatch):
    calls: dict[str, list] = {"evidence": [], "toc": []}

    def fake_ask(question, version_id, use_llm=None, **kw):
        calls["toc"].append({"question": question, **kw})
        return {"answer": f"TOC answer: {question}", "citations": [], "intent": "semantic_question",
                "answer_mode": "llm", "latency_ms": 2}

    def fake_evidence(question, version_id, *, on_step=None, **kw):
        calls["evidence"].append({"question": question, "version_id": version_id, **kw})
        if calls.get("fail"):
            raise RuntimeError("agent exploded")
        for i, t in enumerate(("plan", "hybrid_retrieve", "search_visual"), 1):
            on_step({"n": i, "tool": t, "summary": f"step {t}"})
        return {"answer": "The skid is shown [1].", "citations": [CITE], "intent": "semantic_question",
                "answer_mode": "evidence_agent", "latency_ms": 5,
                "plan": {"mode": "agent", "steps": [{"n": 1, "tool": "plan", "summary": "x"}], "gate": {"ok": True},
                         "turns": 2, "forced_final": False}}

    monkeypatch.setattr(chat, "ask", fake_ask)
    monkeypatch.setattr(chat, "evidence_ask", fake_evidence)
    return calls


def _audit(client, chat_id):
    return [x["action"] for x in client.get("/api/admin/audit", params={"target_id": chat_id}).json()]


def test_engine_is_stored_patched_and_audited(client, monkeypatch):
    c = client.post("/api/chats", json={}).json()
    assert c["engine"] == "toc"
    e = client.post("/api/chats", json={"engine": "evidence"}).json()
    assert e["engine"] == "evidence" and client.get(f"/api/chats/{e['id']}").json()["engine"] == "evidence"
    assert client.post("/api/chats", json={"engine": "magic"}).status_code == 422
    p = client.patch(f"/api/chats/{c['id']}", json={"engine": "evidence"}).json()
    assert p["engine"] == "evidence"
    assert client.patch(f"/api/chats/{c['id']}", json={"title": "Renamed"}).json()["engine"] == "evidence"
    assert "chat.engine_change" in _audit(client, c["id"])
    assert any(x["engine"] == "evidence" for x in client.get("/api/chats").json() if x["id"] == c["id"])
    monkeypatch.setattr(chat, "default_engine", lambda: "evidence")
    assert client.post("/api/chats", json={}).json()["engine"] == "evidence"


def test_default_engine_from_profile(monkeypatch):
    import eidos.registry as reg

    monkeypatch.setattr(reg, "get_profile", lambda key="generic", s=None: {"query": {"default_engine": "evidence"}})
    assert chat.default_engine() == "evidence"
    monkeypatch.setattr(reg, "get_profile", lambda key="generic", s=None: {"query": {"default_engine": "bogus"}})
    assert chat.default_engine() == "toc"
    monkeypatch.setattr(reg, "get_profile", lambda key="generic", s=None: {})
    assert chat.default_engine() == "toc"


def test_evidence_chat_streams_steps_and_sources(client, engines):
    c = client.post("/api/chats", json={"engine": "evidence"}).json()
    r = client.post(f"/api/chats/{c['id']}/messages", json={"content": "What does section A-A show?"})
    assert r.status_code == 200
    evs = parse_sse(r.text)
    names = [e for e, _ in evs]
    assert names[0] == "start" and names[1:4] == ["step", "step", "step"]
    assert names.index("delta") > 3 and names[-1] == "done" and "error" not in names
    assert [d["tool"] for e, d in evs if e == "step"] == ["plan", "hybrid_retrieve", "search_visual"]
    src = next(d for e, d in evs if e == "sources")["sources"][0]
    assert src["evidence_kind"] == "drawing_view" and src["basis"] == "drawing_shows" and src["channels"] == ["visual"]
    assert src["view_label"] == "SECTION A-A" and "/crop?" in src["thumb_url"] and src["crop_url"]
    msg = next(d for e, d in evs if e == "done")["message"]
    assert msg["meta"]["engine"] == "evidence" and msg["meta"]["answer_mode"] == "evidence_agent"
    assert msg["meta"]["evidence"]["gate_ok"] is True and "engine_fallback" not in msg["meta"]
    assert engines["evidence"] and not engines["toc"]
    # the persona + instructions reach the agent too
    assert engines["evidence"][0]["instructions"]
    # regenerate with an explicit engine override (this message only)
    r2 = client.post(f"/api/chats/{c['id']}/messages/{msg['id']}/regenerate", params={"stream": "false"},
                     json={"engine": "toc"}).json()
    assert r2["assistant_message"]["meta"]["engine"] == "toc" and engines["toc"]
    assert client.get(f"/api/chats/{c['id']}").json()["engine"] == "evidence"


def test_evidence_failure_falls_back_to_ask(client, engines):
    engines["fail"] = True
    c = client.post("/api/chats", json={"engine": "evidence"}).json()
    d = client.post(f"/api/chats/{c['id']}/messages", params={"stream": "false"},
                    json={"content": "pump capacity?"}).json()
    meta = d["assistant_message"]["meta"]
    assert meta["engine"] == "evidence" and "agent exploded" in meta["engine_fallback"]
    assert d["assistant_message"]["content"].startswith("TOC answer") and engines["toc"]


def test_toc_chat_unchanged(client, engines):
    c = client.post("/api/chats", json={}).json()
    r = client.post(f"/api/chats/{c['id']}/messages", json={"content": "What is the design pressure?"})
    names = [e for e, _ in parse_sse(r.text)]
    assert "step" not in names and names[0] == "start" and names[-1] == "done"
    assert engines["toc"] and not engines["evidence"]
    done = parse_sse(r.text)[-1][1]["message"]
    assert done["meta"]["engine"] == "toc" and "engine_fallback" not in done["meta"]


def test_v1_answer_meta_has_no_engine(engines):
    out = chat.answer("What is the design pressure?", [], None)
    assert out["ok"] and "engine" not in out["meta"] and engines["toc"]


@pytest.fixture()
def bg_probe():
    from eidos.pipeline import stages as st

    @st.stage("zz_c_bg_probe", order=999, label="Background probe (C tests)", background=True)
    def _run(ctx):
        return st.StageResult(ok=True)

    yield
    st._REGISTRY.pop("zz_c_bg_probe", None)


@pytest.fixture()
def ready_version(ws_db, status):
    from graph_synth import build_graph_version, delete_graph_version

    v = build_graph_version("engine")
    vid = str(v["version_id"])
    status(vid, "ready")
    yield vid
    delete_graph_version(v)


def test_evidence_index_starts_an_evidence_run(client, fake_launch, bg_probe, ready_version):
    c = client.post("/api/chats", json={"engine": "evidence"}).json()
    assert client.post(f"/api/chats/{c['id']}/evidence-index").status_code == 409  # nothing to index yet
    client.post(f"/api/chats/{c['id']}/attachments/link", json={"version_ids": [ready_version]})
    r = client.post(f"/api/chats/{c['id']}/evidence-index")
    assert r.status_code == 201, r.text
    run = r.json()["runs"][0]
    assert run["preset"] == "evidence" and run["version_id"] == ready_version and "zz_c_bg_probe" in run["stages"]
    assert not {"render", "index", "docling"} & set(run["stages"])
    assert fake_launch and fake_launch[-1]["args"][0] == "run-worker"
    assert "chat.evidence_index_start" in _audit(client, c["id"])
    again = client.post(f"/api/chats/{c['id']}/evidence-index")
    assert again.status_code == 409 and "resume or kill it first" in again.json()["detail"]
